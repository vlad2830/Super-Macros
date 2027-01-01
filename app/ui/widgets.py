from dataclasses import replace

from PySide6.QtCore import QPropertyAnimation, QEasingCurve, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from app.core.events import PlaybackOptions
from . import style
from .style import tr

ALIGN = Qt.AlignmentFlag
ROLE = Qt.ItemDataRole
DROP = Qt.DropAction


def label(text="", name=""):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if name:
        widget.setObjectName(name)
    return widget


def button(text, callback, name="", icon=None):
    widget = QPushButton(text)
    if name:
        widget.setObjectName(name)
    if icon:
        widget.setIcon(style.icon(icon))
    widget.clicked.connect(callback)
    return widget


def panel(name="panel"):
    frame = QFrame()
    frame.setObjectName(name)
    return frame


def select(combo, value):
    index = combo.findData(value)
    combo.setCurrentIndex(max(0, index))


def folder_combo(repository, current=None, exclude=None):
    combo = QComboBox()
    combo.addItem(tr("Library root", "Корень библиотеки"), None)
    children = {}
    for folder in repository.folders():
        children.setdefault(folder["parent"], []).append(folder)
    stack = [(folder, 0) for folder in reversed(children.get(None, ()))]
    while stack:
        folder, depth = stack.pop()
        if folder["id"] == exclude:
            continue
        combo.addItem("    " * depth + folder["name"], folder["id"])
        stack.extend((child, depth + 1) for child in reversed(children.get(folder["id"], ())))
    select(combo, current)
    return combo


def dialog_buttons(dialog):
    controls = QDialogButtonBox()
    ok = controls.addButton(tr("Save", "Сохранить"), QDialogButtonBox.ButtonRole.AcceptRole)
    ok.setObjectName("primary")
    controls.addButton(tr("Cancel", "Отмена"), QDialogButtonBox.ButtonRole.RejectRole)
    controls.accepted.connect(dialog.accept)
    controls.rejected.connect(dialog.reject)
    return controls


class NameDialog(QDialog):
    def __init__(self, parent, title, name, folders=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        layout = QFormLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        self.name = QLineEdit(name)
        self.name.setMaxLength(160)
        self.name.selectAll()
        layout.addRow(tr("Name", "Название"), self.name)
        if folders is not None:
            layout.addRow(tr("Folder", "Папка"), folders)
        self.folders = folders
        controls = dialog_buttons(self)
        save = controls.buttons()[0]
        save.setEnabled(bool(name.strip()))
        self.name.textChanged.connect(lambda value: save.setEnabled(bool(value.strip())))
        layout.addRow(controls)
        self.setMinimumWidth(410)


class OptionsForm(QWidget):
    def __init__(self, options, changed=None):
        super().__init__()
        self.options = options
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.speed = QDoubleSpinBox()
        self.speed.setRange(0.1, 10)
        self.speed.setDecimals(2)
        self.speed.setSingleStep(0.1)
        self.speed.setSuffix("×")
        self.repeats = QSpinBox()
        self.repeats.setRange(0, 1_000_000)
        self.repeats.setSpecialValueText(tr("Infinite", "Бесконечно"))
        self.lead_ms, self.gap_ms = QSpinBox(), QSpinBox()
        for field in (self.lead_ms, self.gap_ms):
            field.setRange(0, 3_600_000)
            field.setSingleStep(100)
            field.setSuffix(tr(" ms", " мс"))
        self.relative = QCheckBox(tr("Relative to cursor", "От положения курсора"))
        for title, field in (
            (tr("Speed", "Скорость"), self.speed), (tr("Repeats", "Повторы"), self.repeats),
            (tr("Start delay", "Перед запуском"), self.lead_ms),
            (tr("Repeat delay", "Между повторами"), self.gap_ms),
            (tr("Coordinates", "Координаты"), self.relative),
        ):
            form.addRow(title, field)
        self.set_options(options)
        if changed:
            for field in (self.speed, self.repeats, self.lead_ms, self.gap_ms):
                field.editingFinished.connect(changed)
            self.relative.toggled.connect(changed)

    def set_options(self, options):
        self.options = options
        self.relative.setEnabled(options.advanced.mode == "global")
        for key in ("speed", "repeats", "lead_ms", "gap_ms", "relative"):
            value = getattr(options, key)
            field = getattr(self, key)
            before = field.blockSignals(True)
            if isinstance(field, QCheckBox):
                field.setChecked(value)
            else:
                field.setValue(value)
            field.blockSignals(before)

    def value(self):
        return replace(self.options, speed=self.speed.value(), repeats=self.repeats.value(),
                       lead_ms=self.lead_ms.value(), gap_ms=self.gap_ms.value(),
                       relative=self.relative.isChecked())


class Overlay(QWidget):
    def __init__(self):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
                         | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        inner = panel("transport")
        row = QHBoxLayout(inner)
        row.setContentsMargins(13, 7, 13, 7)
        self.dot = label("●")
        self.status = label("", "status")
        row.addWidget(self.dot)
        row.addWidget(self.status)
        layout.addWidget(inner)

    def update_status(self, text, color, visible):
        if not visible:
            self.hide()
            return
        self.dot.setStyleSheet(f"color: {color}")
        self.status.setText(text)
        if not self.isVisible():
            screen = QGuiApplication.screenAt(QGuiApplication.primaryScreen().availableGeometry().center())
            area = screen.availableGeometry()
            self.adjustSize()
            self.move(area.right() - self.width() - 24, area.top() + 24)
            self.show()


class Toast(QFrame):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("transport")
        self.message = label()
        self.message.setWordWrap(True)
        box = QVBoxLayout(self)
        box.setContentsMargins(14, 8, 14, 8)
        box.addWidget(self.message)
        self.animation = QPropertyAnimation(self, b"pos")
        self.animation.setDuration(190)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.hide()

    def display(self, text):
        from PySide6.QtCore import QPoint, QTimer

        if hasattr(self, "timer"):
            self.timer.stop()
        else:
            self.timer = QTimer(self, singleShot=True)
            self.timer.timeout.connect(self.hide)
        self.message.setText(text)
        self.setFixedWidth(min(390, self.parentWidget().width() - 28))
        self.adjustSize()
        end = QPoint(self.parentWidget().width() - self.width() - 20,
                     self.parentWidget().height() - self.sizeHint().height() - 84)
        self.animation.stop()
        self.animation.setStartValue(end + QPoint(0, 16))
        self.animation.setEndValue(end)
        self.resize(self.width(), self.sizeHint().height())
        self.show()
        self.raise_()
        self.animation.start()
        self.timer.start(4200)
