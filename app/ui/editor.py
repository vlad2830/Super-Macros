from bisect import bisect_left, bisect_right
from dataclasses import replace
import json

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout,
    QHeaderView, QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QSpinBox,
    QTableView, QVBoxLayout, QWidget,
)

from app.core.editing import cap_pauses, move_rows, rebase
from app.core.events import (
    BUTTON_NAMES, CLICK_SCROLL_KINDS, Event, KEY_KINDS, KEY_NAMES, KINDS, LONG_MAX, LONG_MIN, NS,
    ns_text, parse_seconds, validate_sequence,
)
from . import style
from .style import tr
from .widgets import ALIGN, ROLE, button, dialog_buttons, select

EVENT_COLORS = ("#8d7aff", "#b6a8ff", "#64a6fa", "#44c8ac", "#84e6ce", "#efab61", "#559be6",
                "#f277a3", "#f67bbc", "#ffa5b4", "#d0a6ff")


def kind_name(kind):
    pairs = {
        "key_down": ("Key down", "Нажатие клавиши"), "key_up": ("Key up", "Отпускание клавиши"),
        "move": ("Cursor move", "Курсор"), "button_down": ("Button down", "Нажатие кнопки"),
        "button_up": ("Button up", "Отпускание кнопки"), "wheel": ("Wheel", "Колесо"),
        "move_relative": ("Relative mouse move", "Смещение мыши"),
        "text": ("Text", "Текст"), "invoke": ("Invoke", "Вызов"), "toggle": ("Toggle", "Переключение"),
        "select": ("Select", "Выбор"),
    }
    return tr(*pairs[kind])


class EventModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.events = []
        self.edit_time = None

    def reset_events(self, events):
        self.beginResetModel()
        self.events = events
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.events)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 6

    def headerData(self, section, orientation, role=ROLE.DisplayRole):
        if role == ROLE.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return ("#", tr("Event", "Событие"), tr("Input", "Ввод"), "X, Y",
                    tr("Time, s", "Время, с"), tr("Delay, s", "Пауза, с"))[section]
        return None

    def data(self, index, role=ROLE.DisplayRole):
        if not index.isValid():
            return None
        row, column = index.row(), index.column()
        event = self.events[row]
        if role in (ROLE.DisplayRole, ROLE.EditRole):
            if column == 0:
                return row + 1
            if column == 1:
                return kind_name(event.kind)
            if column == 2:
                return event.name
            if column == 3:
                if event.at_cursor:
                    return tr("At current cursor", "У текущего курсора")
                return f"{event.x}, {event.y}" if event.has_position else ""
            previous = self.events[row - 1].t_ns if column == 5 and row else 0
            return ns_text(event.t_ns - previous)
        if role == ROLE.TextAlignmentRole and column in (0, 4, 5):
            return ALIGN.AlignRight | ALIGN.AlignVCenter
        if role == ROLE.ForegroundRole and column == 1:
            return QColor(EVENT_COLORS[KINDS.index(event.kind)]).darker(125 if style.theme == "light" else 100)
        return None

    def flags(self, index):
        flags = super().flags(index)
        if index.isValid() and index.column() in (4, 5):
            flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index, value, role=ROLE.EditRole):
        if index.isValid() and role == ROLE.EditRole and self.edit_time:
            return self.edit_time(index.row(), index.column(), str(value))
        return False


class Timeline(QWidget):
    clicked = Signal(int)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(78)
        self.setMaximumHeight(94)
        self.setToolTip(tr("Click the timeline to select the nearest event.",
                           "Щёлкните по шкале, чтобы выбрать ближайшее событие."))
        self.events = []
        self.times = []
        self.lanes = []
        self.current = -1

    def reset_events(self, events):
        self.events = events
        self.times = [event.t_ns for event in events]
        lanes = {kind: [] for kind in KINDS}
        for event in events:
            lanes[event.kind].append(event.t_ns)
        self.lanes = list(lanes.values())
        self.current = -1
        self.update()

    def mark(self, index):
        self.current = index
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(style.palette["line"])))
        p.setBrush(QColor(style.palette["raised"]))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        x0, width = 13, max(1, self.width() - 26)
        y = self.height() - 25
        p.drawLine(x0, y, x0 + width, y)
        if not self.times:
            p.setPen(QColor(style.palette["muted"]))
            p.drawText(self.rect(), ALIGN.AlignCenter, tr("Timeline", "Временная шкала"))
            return
        duration = max(1, self.times[-1])
        metrics = QFontMetrics(p.font())
        ticks = 4 if width > 330 else 2
        for index in range(ticks + 1):
            x = x0 + width * index // ticks
            p.setPen(QColor(style.palette["line"]))
            p.drawLine(x, 6, x, y + 3)
            p.setPen(QColor(style.palette["muted"]))
            value = f"{duration * index / (ticks * NS):.2f}"
            offset = 0 if index == 0 else metrics.horizontalAdvance(value) if index == ticks else metrics.horizontalAdvance(value) // 2
            p.drawText(x - offset, y + 16, value)
        for lane, times in enumerate(self.lanes):
            if not times:
                continue
            p.setPen(QPen(QColor(EVENT_COLORS[lane]), 1.5))
            lane_y = 9 + lane * max(4, (y - 13) // len(self.lanes))
            if len(times) <= 2 * width:
                for timestamp in times:
                    x = x0 + timestamp * width // duration
                    p.drawLine(x, lane_y, x, lane_y + 4)
            else:
                index = 0
                while index < len(times):
                    pixel = times[index] * width // duration
                    x = x0 + pixel
                    p.drawLine(x, lane_y, x, lane_y + 4)
                    index = bisect_left(times, ((pixel + 1) * duration + width - 1) // width, index + 1)
        if 0 <= self.current < len(self.times):
            x = x0 + self.times[self.current] * width // duration
            p.setPen(QPen(QColor(style.accent), 2))
            p.drawLine(x, 6, x, y)

    def mousePressEvent(self, event):
        if not self.times:
            return
        target = int((event.position().x() - 13) * self.times[-1] / max(1, self.width() - 26))
        index = min(len(self.times) - 1, bisect_left(self.times, target))
        if index and abs(self.times[index - 1] - target) < abs(self.times[index] - target):
            index -= 1
        self.clicked.emit(index)


def numeric(value, low, high):
    field = QSpinBox()
    field.setRange(low, high)
    field.setValue(value)
    return field


class EventDialog(QDialog):
    def __init__(self, parent, event):
        super().__init__(parent)
        self.setWindowTitle(tr("Event properties", "Параметры события"))
        self.setMinimumWidth(380)
        self.form = QFormLayout(self)
        self.form.setContentsMargins(18, 18, 18, 18)
        self.kind = QComboBox()
        for kind in KINDS:
            self.kind.addItem(kind_name(kind), kind)
        select(self.kind, event.kind)
        self.form.addRow(tr("Event", "Событие"), self.kind)
        self.timestamp = QLineEdit(ns_text(event.t_ns))
        self.form.addRow(tr("Time in seconds", "Время в секундах"), self.timestamp)
        self.text = QLineEdit(event.text)
        self.text.setMaxLength(1024)
        self.form.addRow(tr("Text", "Текст"), self.text)
        self.code = numeric(event.code or 65, 0, 255)
        self.scan = numeric(event.scan, 0, 65535)
        self.extended = QCheckBox()
        self.extended.setChecked(event.extended)
        self.key = QComboBox()
        self.key.addItem(tr("Custom VK", "Произвольный VK"), None)
        for code, name in sorted(KEY_NAMES.items(), key=lambda entry: entry[1]):
            self.key.addItem(name, code)
        select(self.key, event.code)
        self.key.activated.connect(lambda: self.code.setValue(self.key.currentData())
                                   if self.key.currentData() is not None else None)
        self.code.valueChanged.connect(lambda value: select(self.key, value))
        self.mouse_button = QComboBox()
        for code, name in BUTTON_NAMES.items():
            self.mouse_button.addItem(name, code)
        select(self.mouse_button, event.code)
        self.x, self.y = numeric(event.x, LONG_MIN, LONG_MAX), numeric(event.y, LONG_MIN, LONG_MAX)
        self.dx, self.dy = numeric(event.dx, LONG_MIN, LONG_MAX), numeric(event.dy, LONG_MIN, LONG_MAX)
        self.at_cursor = QCheckBox()
        self.at_cursor.setChecked(event.at_cursor)
        for title, field in (
            (tr("Key", "Клавиша"), self.key), ("VK (0–255)", self.code),
            (tr("Scan code", "Скан-код"), self.scan), (tr("Extended", "Расширенная"), self.extended),
            (tr("Button", "Кнопка мыши"), self.mouse_button),
            (tr("At current cursor", "У текущего курсора"), self.at_cursor),
            ("X", self.x), ("Y", self.y), ("ΔX", self.dx), ("ΔY", self.dy),
        ):
            self.form.addRow(title, field)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.form.addRow(self.error)
        self.form.addRow(dialog_buttons(self))
        self.kind.currentIndexChanged.connect(self.update_rows)
        self.at_cursor.toggled.connect(self.update_rows)
        self.update_rows()
        self.result_event = None

    def update_rows(self):
        kind = self.kind.currentData()
        keyboard = kind in KEY_KINDS
        for field in (self.key, self.code, self.scan, self.extended):
            self.form.setRowVisible(field, keyboard)
        self.form.setRowVisible(self.mouse_button, kind.startswith("button"))
        self.form.setRowVisible(self.at_cursor, kind in CLICK_SCROLL_KINDS)
        self.form.setRowVisible(self.text, kind == "text")
        positioned = kind == "move" or (kind in CLICK_SCROLL_KINDS and not self.at_cursor.isChecked())
        for field in (self.x, self.y):
            self.form.setRowVisible(field, positioned)
        delta_range = (-32768, 32767) if kind == "wheel" else (LONG_MIN, LONG_MAX)
        for field in (self.dx, self.dy):
            field.setRange(*delta_range)
            self.form.setRowVisible(field, kind in ("wheel", "move_relative"))

    def accept(self):
        try:
            kind = self.kind.currentData()
            timestamp = parse_seconds(self.timestamp.text())
            if kind in KEY_KINDS:
                self.result_event = Event(timestamp, kind, self.code.value(), self.scan.value(), self.extended.isChecked())
            elif kind in ("text", "invoke", "toggle", "select"):
                self.result_event = Event(timestamp, kind, text=self.text.text() if kind == "text" else "")
            elif kind == "move_relative":
                self.result_event = Event(timestamp, kind, dx=self.dx.value(), dy=self.dy.value())
            else:
                at_cursor = kind in CLICK_SCROLL_KINDS and self.at_cursor.isChecked()
                self.result_event = Event(timestamp, kind, code=self.mouse_button.currentData() if kind.startswith("button") else 0,
                                          x=0 if at_cursor else self.x.value(), y=0 if at_cursor else self.y.value(),
                                          dx=self.dx.value() if kind == "wheel" else 0,
                                          dy=self.dy.value() if kind == "wheel" else 0, at_cursor=at_cursor)
        except ValueError as exc:
            self.error.setText(str(exc))
            return
        super().accept()


class Editor(QWidget):
    def __init__(self, save, notify, merge_source):
        super().__init__()
        self.save, self.notify, self.merge_source = save, notify, merge_source
        self.macro_id = None
        self.dirty = False
        self.undo_stack, self.redo_stack = [], []
        self.model = EventModel()
        self.model.edit_time = self.edit_time
        self.autosave = QTimer(self, singleShot=True)
        self.autosave.setInterval(240)
        self.autosave.timeout.connect(self.flush)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(7)
        self.timeline = Timeline()
        layout.addWidget(self.timeline)
        row = QHBoxLayout()
        row.addWidget(button(tr("+ Event", "+ Событие"), self.add))
        row.addWidget(button(tr("Undo", "Отмена"), self.undo))
        row.addWidget(button(tr("Redo", "Повтор"), self.redo))
        self.more = QPushButton("⋯")
        self.more.setAccessibleName(tr("Event actions", "Действия с событиями"))
        self.more.setMenu(self.menu(self.more))
        row.addWidget(self.more)
        row.addStretch()
        layout.addLayout(row)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(36)
        for col, width in enumerate((42, 114, 110, 100, 103, 103)):
            header.resizeSection(col, width)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.doubleClicked.connect(lambda index: self.edit() if index.column() < 4 else None)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        context = self.menu(self.table)
        self.table.customContextMenuRequested.connect(lambda point: context.exec(
            self.table.viewport().mapToGlobal(point)))
        self.table.selectionModel().currentRowChanged.connect(lambda index: self.timeline.mark(index.row()))
        self.timeline.clicked.connect(self.table.selectRow)
        layout.addWidget(self.table, 1)
        for keys, handler in (("Ctrl+Z", self.undo), ("Ctrl+Y", self.redo), ("Ctrl+C", self.copy),
                              ("Ctrl+V", self.paste), ("Delete", self.remove)):
            shortcut = QShortcut(QKeySequence(keys), self.table)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(handler)

    def menu(self, parent):
        menu = QMenu(parent)
        for en, ru, handler in (
            ("Edit event", "Изменить событие", self.edit), ("Remove selected", "Удалить выбранное", self.remove),
            ("Copy events", "Копировать события", self.copy), ("Paste events", "Вставить события", self.paste),
            ("Move up", "Выше", lambda: self.move(-1)), ("Move down", "Ниже", lambda: self.move(1)),
            ("Trim to selection", "Обрезать по выделению", self.trim),
            ("Shorten long pauses…", "Сократить длинные паузы…", self.shorten),
            ("Append macro…", "Добавить события макроса…", self.merge),
        ):
            menu.addAction(tr(en, ru), handler)
        return menu

    @property
    def events(self):
        return self.model.events

    def load(self, macro_id, events):
        self.autosave.stop()
        self.macro_id, self.dirty = macro_id, False
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.model.reset_events(events)
        self.timeline.reset_events(events)

    def flush(self):
        self.autosave.stop()
        if self.dirty:
            if not self.save(self.macro_id, self.events):
                return False
            self.dirty = False
        return True

    def _replace(self, events, rows=()):
        self.model.reset_events(events)
        self.timeline.reset_events(events)
        selection = self.table.selectionModel()
        from PySide6.QtCore import QItemSelection, QItemSelectionModel

        if rows and events:
            selected = QItemSelection()
            for row in rows:
                if 0 <= row < len(events):
                    selected.select(self.model.index(row, 0), self.model.index(row, 5))
            selection.select(selected, QItemSelectionModel.SelectionFlag.Select)
            current = self.model.index(min(rows[0], len(events) - 1), 0)
            selection.setCurrentIndex(current, QItemSelectionModel.SelectionFlag.NoUpdate)
            self.table.scrollTo(current)
        self.dirty = True
        self.autosave.start()

    def change(self, events, rows=()):
        if self.macro_id is None:
            return
        self.undo_stack.append(self.events)
        maximum = max(2, min(32, 2_000_000 // max(1, len(self.events))))
        del self.undo_stack[:-maximum]
        self.redo_stack.clear()
        self._replace(events, rows)

    def undo(self):
        if self.undo_stack:
            self.redo_stack.append(self.events)
            self._replace(self.undo_stack.pop())

    def redo(self):
        if self.redo_stack:
            self.undo_stack.append(self.events)
            self._replace(self.redo_stack.pop())

    def rows(self):
        return sorted(index.row() for index in self.table.selectionModel().selectedRows())

    def edit_time(self, row, column, value):
        try:
            timestamp = parse_seconds(value)
            events = self.events.copy()
            original = events[row]
            if column == 5:
                previous = events[row - 1].t_ns if row else 0
                delta = previous + timestamp - original.t_ns
                for index in range(row, len(events)):
                    events[index] = replace(events[index], t_ns=events[index].t_ns + delta)
            else:
                before = events[row - 1].t_ns if row else 0
                after = events[row + 1].t_ns if row + 1 < len(events) else 2**63 - 1
                if not before <= timestamp <= after:
                    raise ValueError(tr("Time must fall between adjacent events.", "Время должно быть между соседними событиями."))
                events[row] = replace(original, t_ns=timestamp)
            self.change(events, [row])
            return True
        except ValueError as exc:
            self.notify(str(exc), True)
            return False

    def add(self):
        rows = self.rows()
        timestamp = self.events[rows[-1]].t_ns if rows else (self.events[-1].t_ns if self.events else 0)
        dialog = EventDialog(self, Event(timestamp, "key_down", code=65))
        if dialog.exec():
            result = self.events.copy()
            index = bisect_right(self.timeline.times, dialog.result_event.t_ns)
            result.insert(index, dialog.result_event)
            self.change(result, [index])

    def edit(self):
        rows = self.rows()
        if not rows:
            return
        row = rows[0]
        dialog = EventDialog(self, self.events[row])
        if dialog.exec():
            result = self.events.copy()
            old = result.pop(row)
            timestamps = self.timeline.times.copy()
            timestamps.pop(row)
            index = row if old.t_ns == dialog.result_event.t_ns else bisect_right(timestamps, dialog.result_event.t_ns)
            result.insert(index, dialog.result_event)
            self.change(result, [index])

    def remove(self):
        rows = set(self.rows())
        if rows:
            self.change([event for index, event in enumerate(self.events) if index not in rows], [min(rows)])

    def move(self, direction):
        rows = self.rows()
        if rows:
            events, chosen = move_rows(self.events, rows, direction)
            if chosen != rows:
                self.change(events, chosen)

    def trim(self):
        rows = self.rows()
        if rows:
            self.change(rebase(self.events[rows[0]:rows[-1] + 1]), [0])

    def shorten(self):
        value, ok = QInputDialog.getInt(self, tr("Shorten pauses", "Сократить паузы"),
                                        tr("Maximum pause (ms)", "Максимальная пауза (мс)"), 400, 0, 3_600_000)
        if ok and self.events:
            self.change(cap_pauses(self.events, value * 1_000_000))

    def copy(self):
        rows = self.rows()
        if rows:
            data = [self.events[index] for index in rows]
            QApplication.clipboard().setText(json.dumps({"super-macros-events": [e.to_dict() for e in rebase(data)]}))
            self.notify(tr("Events copied", "События скопированы"))

    def paste(self):
        try:
            data = json.loads(QApplication.clipboard().text())
            pasted = [Event(**item) for item in data["super-macros-events"]]
            validate_sequence(pasted)
            if pasted:
                self._append(pasted, 0, after_selection=True)
        except (KeyError, TypeError, ValueError):
            self.notify(tr("Clipboard has no valid events.", "В буфере обмена нет корректных событий."), True)

    def merge(self):
        addition = self.merge_source(self.macro_id)
        if addition:
            gap, ok = QInputDialog.getInt(self, tr("Append macro", "Объединить макросы"),
                                           tr("Pause between macros (ms)", "Пауза между макросами (мс)"),
                                           250, 0, 3_600_000)
            if ok:
                self._append(addition, gap * 1_000_000)

    def _append(self, addition, gap, after_selection=False):
        rows = self.rows() if after_selection else []
        index = rows[-1] + 1 if rows else len(self.events)
        base = self.events[index - 1].t_ns if index else 0
        try:
            pasted = rebase(addition, base + gap)
            offset = pasted[-1].t_ns - base
            tail = [replace(event, t_ns=event.t_ns + offset) for event in self.events[index:]]
            self.change(self.events[:index] + pasted + tail, list(range(index, index + len(pasted))))
        except ValueError as exc:
            self.notify(str(exc), True)
