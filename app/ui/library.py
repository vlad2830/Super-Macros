from datetime import datetime
import json

from PySide6.QtCore import QAbstractTableModel, QByteArray, QMimeData, QModelIndex, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableView, QTreeWidget, QTreeWidgetItem

from app.core.events import NS
from . import style
from .style import tr
from .widgets import ALIGN, DROP, ROLE

MIME_MACROS = "application/x-super-macros-library-ids"
MIME_FOLDER = "application/x-super-macros-folder-id"


def elapsed_text(nanos):
    seconds = max(0, nanos) // 1_000_000_000
    return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}" if seconds >= 3600 else f"{seconds // 60:02d}:{seconds % 60:02d}"


def duration_text(nanos):
    if nanos < 60 * NS:
        suffix = tr("s", "с")
        return f"{nanos / NS:.2f} {suffix}"
    return elapsed_text(nanos)


class LibraryModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.items = []

    def reset_items(self, items):
        self.beginResetModel()
        self.items = items
        self.endResetModel()

    def update_item(self, item):
        for row, current in enumerate(self.items):
            if current.id == item.id:
                self.items[row] = item
                self.dataChanged.emit(self.index(row, 0), self.index(row, 4))
                return

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 5

    def headerData(self, section, orientation, role=ROLE.DisplayRole):
        if role == ROLE.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return (tr("Macro", "Макрос"), tr("Duration", "Длина"), tr("Events", "События"),
                    tr("Created", "Создан"), tr("Hotkey", "Клавиши"))[section]
        return None

    def data(self, index, role=ROLE.DisplayRole):
        if not index.isValid():
            return None
        item = self.items[index.row()]
        col = index.column()
        if role == ROLE.DisplayRole:
            if col == 0:
                return f"★  {item.name}" if item.favorite else item.name
            if col == 1:
                return duration_text(item.duration)
            if col == 2:
                return str(item.count)
            if col == 3:
                return datetime.fromtimestamp(item.created / NS).strftime("%d.%m.%Y" if style.language == "ru" else "%Y-%m-%d")
            return item.hotkey or "–"
        if role == ROLE.ForegroundRole and col == 0 and item.color:
            color = QColor(item.color)
            return color.darker(150) if style.theme == "light" else color
        if role == ROLE.TextAlignmentRole and col in (1, 2):
            return ALIGN.AlignRight | ALIGN.AlignVCenter
        if role == ROLE.ToolTipRole:
            return item.name if col == 0 else None
        return None

    def flags(self, index):
        flags = super().flags(index)
        if index.isValid() and not self.items[index.row()].deleted:
            flags |= Qt.ItemFlag.ItemIsDragEnabled
        return flags

    def mimeTypes(self):
        return [MIME_MACROS]

    def mimeData(self, indexes):
        ids = sorted({self.items[index.row()].id for index in indexes if not self.items[index.row()].deleted})
        data = QMimeData()
        data.setData(MIME_MACROS, QByteArray(json.dumps(ids).encode()))
        return data

    def supportedDragActions(self):
        return DROP.MoveAction


class LibraryTable(QTableView):
    def __init__(self):
        super().__init__()
        self.macros = LibraryModel()
        self.setModel(self.macros)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.setDefaultDropAction(DROP.MoveAction)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setWordWrap(False)
        header = self.horizontalHeader()
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(53)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in enumerate((160, 65, 69, 92, 83)):
            header.resizeSection(column, width)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(40)
        self.setMinimumWidth(225)

    def ids(self):
        return [self.macros.items[index.row()].id for index in self.selectionModel().selectedRows()]

    def selected(self):
        index = self.currentIndex()
        if index.isValid() and self.selectionModel().isRowSelected(index.row(), QModelIndex()):
            return self.macros.items[index.row()].id
        ids = self.ids()
        return ids[0] if ids else None


class Sidebar(QTreeWidget):
    moved = Signal(list, object)
    folder_moved = Signal(int, object)

    def __init__(self):
        super().__init__()
        self.setHeaderHidden(True)
        self.setIndentation(13)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(DROP.MoveAction)
        self.setDropIndicatorShown(False)
        self.setUniformRowHeights(True)
        self.setMinimumWidth(145)
        self.nodes = {}

    def scope(self):
        item = self.currentItem()
        return item.data(0, ROLE.UserRole) if item else ("all", None)

    def populate(self, folders, selected):
        expanded = {identity for (kind, identity), node in self.nodes.items() if kind == "folder" and node.isExpanded()}
        initial = not self.nodes
        self.blockSignals(True)
        self.clear()
        self.nodes = {}

        def add(text, picture, scope, parent=None):
            item = QTreeWidgetItem([text])
            item.setData(0, ROLE.UserRole, scope)
            item.setIcon(0, style.icon(picture))
            if scope[0] != "folder":
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
            if parent:
                parent.addChild(item)
            else:
                self.addTopLevelItem(item)
            self.nodes[scope] = item
            return item

        add(tr("All macros", "Все макросы"), "all", ("all", None))
        add(tr("Favorites", "Избранное"), "star", ("favorites", None))
        add(tr("Recent", "Недавние"), "clock", ("recent", None))
        root = add(tr("Folders", "Папки"), "folder", ("folders", None))
        children = {}
        for folder in folders:
            children.setdefault(folder["parent"], []).append(folder)
        stack = [(folder, root) for folder in reversed(children.get(None, ()))]
        while stack:
            folder, parent = stack.pop()
            node = add(folder["name"], "folder", ("folder", folder["id"]), parent)
            stack.extend((child, node) for child in reversed(children.get(folder["id"], ())))
            if folder["id"] in expanded or initial:
                node.setExpanded(True)
        root.setExpanded(True)
        add(tr("Trash", "Корзина"), "trash", ("trash", None))
        add(tr("Active Tasks", "Активные задачи"), "play", ("tasks", None))
        add(tr("Diagnostics", "Диагностика"), "clock", ("diagnostics", None))
        add(tr("Settings", "Настройки"), "settings", ("settings", None))
        node = self.nodes.get(selected, self.nodes[("all", None)])
        parent = node.parent()
        while parent:
            parent.setExpanded(True)
            parent = parent.parent()
        self.setCurrentItem(node)
        self.blockSignals(False)

    def mimeData(self, items):
        data = QMimeData()
        if items:
            scope = items[0].data(0, ROLE.UserRole)
            if scope[0] == "folder":
                data.setData(MIME_FOLDER, QByteArray(str(scope[1]).encode()))
        return data

    def target(self, event):
        item = self.itemAt(event.position().toPoint())
        return item.data(0, ROLE.UserRole) if item else None

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(MIME_MACROS) or event.mimeData().hasFormat(MIME_FOLDER):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        target = self.target(event)
        if target and target[0] in ("folder", "folders", "all"):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        target = self.target(event)
        if not target or target[0] not in ("folder", "folders", "all"):
            event.ignore()
            return
        data = event.mimeData()
        if data.hasFormat(MIME_MACROS):
            self.moved.emit(json.loads(bytes(data.data(MIME_MACROS))), target[1])
        elif data.hasFormat(MIME_FOLDER):
            self.folder_moved.emit(int(bytes(data.data(MIME_FOLDER))), target[1])
        event.acceptProposedAction()
