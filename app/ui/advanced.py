from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
from threading import Thread

from PySide6.QtCore import QFileInfo, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileIconProvider, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QScrollArea, QSpinBox,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from app.core.automation import inspect_elements
from app.core.targets import child_signature, enumerate_handles, foreground, minimized, window_details, windows
from .library import elapsed_text
from .style import tr
from .widgets import ROLE, button, dialog_buttons, label, panel, select

MODES = {
    "global": ("Global Input", "Глобальный ввод"),
    "background": ("Background Input", "Фоновый ввод"),
    "uia": ("UI Automation", "UI Automation"),
    "auto": ("Automatic (target only)", "Автоматически (только цель)"),
}
STATES = {"active": ("Active", "Активно"), "inactive": ("Inactive", "Неактивно"),
          "minimized": ("Minimized", "Свёрнуто")}


def describe_target(target):
    if not target:
        return tr("No target selected", "Цель не выбрана")
    title = target.title or target.window_class
    name = Path(target.executable).name
    pieces = [name, title, target.automation_name or target.automation_id]
    if target.child:
        pieces.append(f"{target.child[-1][0]} #{target.child[-1][1]}")
    return "  ·  ".join(piece for piece in pieces if piece)


class TargetDialog(QDialog):
    elements_ready = Signal(int, object, str)

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(tr("Target Application", "Целевое приложение"))
        self.resize(960, 610)
        self.destination = None
        self.rows = []
        self.native = ()
        self.element = None
        self.icons = QFileIconProvider()
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Search executable, title, PID or HWND", "Поиск по процессу, заголовку, PID или HWND"))
        self.state = QComboBox()
        self.state.addItem(tr("All states", "Все состояния"), "")
        for state, pair in STATES.items():
            self.state.addItem(tr(*pair), state)
        controls.addWidget(self.search, 1)
        controls.addWidget(self.state)
        controls.addWidget(button(tr("Refresh", "Обновить"), self.refresh))
        layout.addLayout(controls)
        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setHeaderLabels([tr("Process", "Процесс"), tr("Window", "Окно"), "PID", "HWND",
                                   tr("State", "Состояние"), tr("Executable path", "Путь к файлу")])
        for number, width in enumerate((154, 224, 67, 94, 103)):
            self.tree.setColumnWidth(number, width)
        layout.addWidget(self.tree, 2)
        self.scope = QComboBox()
        for en, ru, value in (
            ("This window", "Это окно", "window"), ("Process only (unique window)", "Только процесс (одно подходящее окно)", "process"),
            ("Native child window", "Дочернее окно Win32", "child"),
            ("Accessible element", "Элемент UI Automation", "uia"),
        ):
            self.scope.addItem(tr(en, ru), value)
        row = QHBoxLayout()
        row.addWidget(self.scope)
        self.exact = QCheckBox(tr("Match exact title", "Сопоставлять точный заголовок"))
        self.exact.setChecked(True)
        row.addWidget(self.exact)
        row.addStretch()
        row.addWidget(button(tr("Inspect controls", "Найти элементы"), self.inspect))
        layout.addLayout(row)
        self.children = QListWidget()
        self.children.setUniformItemSizes(True)
        layout.addWidget(self.children, 1)
        self.info = label("", "muted")
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        layout.addWidget(dialog_buttons(self))
        self.search.textChanged.connect(self.render)
        self.state.currentIndexChanged.connect(self.render)
        self.tree.currentItemChanged.connect(self.clear_controls)
        self.scope.currentIndexChanged.connect(self.clear_controls)
        self.elements_ready.connect(self.show_elements, Qt.ConnectionType.QueuedConnection)
        self.children.itemDoubleClicked.connect(lambda *_: self.accept())
        self.refresh()

    def refresh(self):
        try:
            self.rows = windows()
            self.render()
        except OSError as exc:
            self.info.setText(str(exc))

    def render(self, *_):
        self.tree.clear()
        text = self.search.text().casefold().strip()
        state = self.state.currentData()
        icons = {}
        for window in self.rows:
            fields = (window.process, window.title, str(window.pid), f"0x{window.hwnd:X}",
                      tr(*STATES[window.state]), window.executable)
            if (state and window.state != state) or (text and text not in " ".join(fields).casefold()):
                continue
            item = QTreeWidgetItem(list(fields))
            item.setData(0, ROLE.UserRole, window)
            if window.executable:
                if window.executable not in icons:
                    icons[window.executable] = self.icons.icon(QFileInfo(window.executable))
                item.setIcon(0, icons[window.executable])
            item.setToolTip(5, window.executable or tr("Executable path is unavailable", "Путь недоступен"))
            self.tree.addTopLevelItem(item)
        if self.tree.topLevelItemCount():
            self.tree.setCurrentItem(self.tree.topLevelItem(0))

    def chosen(self):
        item = self.tree.currentItem()
        return item.data(0, ROLE.UserRole) if item else None

    def clear_controls(self, *_):
        self.children.clear()
        self.info.setText("")

    def inspect(self):
        root = self.chosen()
        if not root:
            return
        scope = self.scope.currentData()
        self.children.clear()
        if scope == "uia":
            self.info.setText(tr("Reading UI Automation elements…", "Чтение элементов UI Automation…"))

            def load():
                try:
                    value, error = inspect_elements(root.hwnd), ""
                except Exception as exc:
                    value, error = [], str(exc)
                try:
                    self.elements_ready.emit(root.hwnd, value, error)
                except RuntimeError:
                    pass

            Thread(target=load, daemon=True, name="Inspect accessibility").start()
        elif scope == "child":
            try:
                for hwnd in enumerate_handles(root.hwnd):
                    child = window_details(hwnd)
                    if child.class_name:
                        spec = child_signature(root.hwnd, hwnd)
                        item = QListWidgetItem(f"{'  ' * (len(spec) - 1)}{child.class_name}  {child.title}  ·  0x{hwnd:X}")
                        item.setData(ROLE.UserRole, spec)
                        self.children.addItem(item)
            except Exception as exc:
                self.info.setText(str(exc))
        else:
            self.info.setText(tr("Choose a child window or accessible element to inspect.",
                                 "Для просмотра элементов выберите дочернее окно или UI Automation."))

    def show_elements(self, hwnd, values, error):
        root = self.chosen()
        if not root or root.hwnd != hwnd or self.scope.currentData() != "uia":
            return
        self.children.clear()
        for automation_id, name, kind in values:
            item = QListWidgetItem(f"{name or '—'}  ·  {automation_id or '—'}  ·  {kind}")
            item.setData(ROLE.UserRole, (automation_id, name, kind))
            self.children.addItem(item)
        self.info.setText(error or tr(f"Accessible elements: {len(values)}", f"Доступных элементов: {len(values)}"))

    def accept(self):
        window = self.chosen()
        if not window or not window.executable:
            self.info.setText(tr("Select an application with a readable executable path.",
                                 "Выберите приложение с доступным путём к исполняемому файлу."))
            return
        scope = self.scope.currentData()
        destination = window.spec(match_title=self.exact.isChecked(), process=scope == "process")
        if scope in ("child", "uia"):
            item = self.children.currentItem()
            if item is None:
                self.info.setText(tr("Inspect controls and select one.", "Найдите элементы и выберите нужный."))
                return
            data = item.data(ROLE.UserRole)
            if scope == "child":
                destination = replace(destination, child=tuple(data))
            else:
                automation_id, name, kind = data
                destination = replace(destination, automation_id=automation_id,
                                      automation_name="" if automation_id else name, automation_type=kind)
        self.destination = destination
        super().accept()


class AdvancedDialog(QDialog):
    def __init__(self, parent, options, probe, test):
        super().__init__(parent)
        self.setWindowTitle(tr("Advanced Playback Settings", "Расширенные настройки воспроизведения"))
        self.resize(575, 620)
        self.options = options
        self.target = options.target
        self.result_options = options
        layout = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        form = QFormLayout(body)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        layout.addWidget(scroll, 1)
        scroll.setWidget(body)

        def combo(name, values, setting):
            field = QComboBox()
            for key, names in values.items():
                field.addItem(tr(*names), key)
            select(field, getattr(options, setting))
            form.addRow(name, field)
            return field

        self.mode = combo(tr("Playback mode", "Режим воспроизведения"), MODES, "mode")
        self.method = combo(tr("Win32 transport", "Способ отправки Win32"),
                            {"auto": ("Automatic", "Автоматически"), "post": ("PostMessage", "PostMessage"),
                             "send": ("SendMessageTimeout", "SendMessageTimeout")}, "method")
        self.coordinates = combo(tr("Coordinates", "Координаты"), {
            "screen": ("Screen pixels", "Пиксели экрана"),
            "client": ("Client area", "Клиентская область"),
            "scaled": ("Scale to client size", "Пропорционально размеру окна"),
            "cursor": ("Relative to physical cursor (Global)", "От курсора (глобальный ввод)"),
        }, "coordinates")
        self.target_label = label(describe_target(self.target), "muted")
        self.target_label.setWordWrap(True)
        form.addRow(tr("Target application", "Целевое приложение"), self.target_label)
        target_row = QHBoxLayout()
        target_row.addWidget(button(tr("Choose…", "Выбрать…"), self.choose))
        target_row.addWidget(button(tr("Clear", "Очистить"), self.clear))
        form.addRow(target_row)
        checks = (
            ("allow_minimized", "Allow minimized target", "Разрешить свёрнутое окно"),
            ("activate", "Restore and activate target on start", "Восстанавливать и активировать окно при запуске"),
            ("preserve_cursor", "Restore cursor after Global Input", "Восстановить курсор после глобального ввода"),
            ("reconnect", "Reconnect when target closes", "Повторно искать закрывшееся окно"),
            ("wait_for_window", "Wait for target on start", "Ожидать окно перед запуском"),
            ("stop_on_close", "Stop if target closes", "Остановить после закрытия окна"),
            ("record_relative", "Record mouse relative to target window", "Записывать мышь относительно целевого окна"),
        )
        self.checks = {}
        for key, en, ru in checks:
            check = QCheckBox(tr(en, ru))
            check.setChecked(getattr(options, key))
            form.addRow(check)
            self.checks[key] = check
        self.timeout_ms, self.retries = QSpinBox(), QSpinBox()
        self.timeout_ms.setRange(50, 60_000)
        self.timeout_ms.setSingleStep(250)
        self.timeout_ms.setSuffix(tr(" ms", " мс"))
        self.timeout_ms.setValue(options.timeout_ms)
        self.retries.setRange(0, 20)
        self.retries.setValue(options.retries)
        form.addRow(tr("Timeout", "Тайм-аут"), self.timeout_ms)
        form.addRow(tr("Lookup retry count", "Повторы поиска окна"), self.retries)
        actions = QHBoxLayout()
        actions.addWidget(button(tr("Check compatibility", "Проверить совместимость"),
                                 lambda: probe(self.value(), self.status.setText)))
        actions.addWidget(button(tr("Send test text…", "Отправить тестовый текст…"), lambda: test(self.value())))
        form.addRow(actions)
        self.status = label("", "muted")
        self.status.setWordWrap(True)
        form.addRow(self.status)
        layout.addWidget(dialog_buttons(self))
        self.mode.currentIndexChanged.connect(self.update_mode)
        self.update_mode()

    def update_mode(self):
        mode = self.mode.currentData()
        self.method.setEnabled(mode in ("auto", "background"))
        self.checks["preserve_cursor"].setEnabled(mode == "global")
        self.status.setText(tr(
            "Background Input and UI Automation leave physical input available. Compatibility depends on the target.",
            "Фоновый ввод и UI Automation оставляют физический ввод доступным. Совместимость зависит от целевого приложения."
        ))

    def choose(self):
        dialog = TargetDialog(self)
        if dialog.exec():
            self.target = dialog.destination
            self.target_label.setText(describe_target(self.target))

    def clear(self):
        self.target = None
        self.target_label.setText(describe_target(None))

    def value(self):
        flags = {key: widget.isChecked() for key, widget in self.checks.items()}
        return replace(self.options, mode=self.mode.currentData(), method=self.method.currentData(),
                       coordinates=self.coordinates.currentData(), target=self.target,
                       timeout_ms=self.timeout_ms.value(), retries=self.retries.value(), **flags)

    def accept(self):
        options = self.value()
        if (options.mode != "global" or options.record_relative or options.activate) and not options.target:
            self.status.setText(tr("Choose a target application.", "Выберите целевое приложение."))
            return
        if options.mode == "uia" and not options.target.has_element:
            self.status.setText(tr("Choose an accessible element in Target Application.",
                                   "Выберите доступный элемент UI Automation в окне выбора цели."))
            return
        self.result_options = options
        super().accept()


class TaskPanel(QWidget):
    def __init__(self, runtime):
        super().__init__()
        self.runtime = runtime
        layout = QVBoxLayout(self)
        layout.addWidget(label(tr("Active Tasks", "Активные задачи"), "heading"))
        card = panel()
        box = QVBoxLayout(card)
        self.table = QTreeWidget()
        self.table.setRootIsDecorated(False)
        self.table.setHeaderLabels([tr("Macro", "Макрос"), tr("Mode / transport", "Режим / способ"),
                                    tr("Target", "Цель"), tr("State", "Состояние"), tr("Cycle", "Цикл"),
                                    tr("Elapsed", "Время")])
        for index, width in enumerate((140, 157, 167, 107, 60)):
            self.table.setColumnWidth(index, width)
        box.addWidget(self.table, 1)
        layout.addWidget(card, 1)
        row = QHBoxLayout()
        row.addWidget(button(tr("Pause / resume selected", "Пауза / продолжить"), self.pause))
        row.addWidget(button(tr("Stop selected", "Остановить выбранную"), self.stop))
        row.addStretch()
        row.addWidget(button(tr("Stop all", "Остановить все"), runtime.tasks.stop_all))
        layout.addLayout(row)

    def current(self):
        item = self.table.currentItem()
        return item.data(0, ROLE.UserRole) if item else None

    def pause(self):
        for task in self.runtime.tasks.list():
            if task.id == self.current():
                task.player.toggle_pause()
                break

    def stop(self):
        self.runtime.tasks.stop_one(self.current())

    def update_tasks(self, tasks):
        chosen = self.current()
        old = {self.table.topLevelItem(i).data(0, ROLE.UserRole): self.table.topLevelItem(i)
               for i in range(self.table.topLevelItemCount())}
        for task in tasks:
            _, paused, elapsed, _, cycle = task.player.snapshot()
            backend = task.backend.backend
            target = backend.target if backend else None
            window = target.window if target else None
            state = (tr("Stopping", "Остановка") if task.stop.is_set() else tr("Paused", "Пауза") if paused else
                     tr("Running", "Выполняется") if cycle else tr("Preparing", "Подготовка"))
            target_state = ("minimized" if minimized(window.hwnd) else
                            "active" if foreground() == window.hwnd else "inactive") if window else None
            window_label = f"{window.title} · {tr(*STATES[target_state])}" if window else "—"
            values = (task.name, backend.name if backend else tr(*MODES[task.mode]),
                      window_label, state, str(cycle), elapsed_text(elapsed))
            item = old.pop(task.id, None)
            if item is None:
                item = QTreeWidgetItem()
                item.setData(0, ROLE.UserRole, task.id)
                self.table.addTopLevelItem(item)
                if chosen is None:
                    self.table.setCurrentItem(item)
                    chosen = task.id
            for index, value in enumerate(values):
                if item.text(index) != value:
                    item.setText(index, value)
        for item in old.values():
            self.table.takeTopLevelItem(self.table.indexOfTopLevelItem(item))


class Diagnostics(QWidget):
    def __init__(self, root):
        super().__init__()
        self.path = root / "playback.log"
        layout = QVBoxLayout(self)
        layout.addWidget(label(tr("Diagnostics", "Диагностика"), "heading"))
        self.view = QPlainTextEdit(readOnly=True)
        self.view.document().setMaximumBlockCount(1000)
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(self.view, 1)
        try:
            if self.path.is_file():
                self.view.setPlainText(self.path.read_text(encoding="utf-8"))
        except OSError:
            pass

    def add(self, stamp, identity, task, message):
        moment = datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M:%S")
        line = f"{moment}  [{identity}]  {task}  |  {message}".replace("\n", " ↵ ")
        self.view.appendPlainText(line)
        try:
            if self.path.exists() and self.path.stat().st_size >= 512_000:
                self.path.replace(self.path.with_suffix(".previous.log"))
            with self.path.open("a", encoding="utf-8") as file:
                file.write(line + "\n")
        except OSError:
            pass
