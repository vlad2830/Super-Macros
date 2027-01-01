from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import json
from time import perf_counter_ns, time, time_ns
from threading import Thread

from PySide6.QtCore import QItemSelectionModel, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
    QInputDialog, QLineEdit, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QScrollArea, QSplitter, QStackedWidget, QTabWidget, QVBoxLayout, QWidget,
)

from app.core import automation
from app.core.events import Event, NS, PlaybackOptions
from app.core.hotkeys import DEFAULTS, bindings
from app.core.recorder import read_journal, recorded_options
from app.core.targets import RecordingCoordinates, deliver, minimized, resolve
from app.services.backup import daily_backup, snapshot
from app.services.preferences import database_path, save as save_preferences
from app.storage.repository import COLORS, Repository
from app.storage.transfer import document, export_file, import_file, parse_document
from . import style
from .advanced import AdvancedDialog, Diagnostics, MODES, TaskPanel, describe_target
from .editor import Editor
from .library import LibraryTable, Sidebar, duration_text, elapsed_text
from .settings import ACCENTS, SettingsPage
from .style import tr
from .tray import Tray
from .widgets import ALIGN, NameDialog, OptionsForm, Overlay, Toast, button, dialog_buttons, folder_combo, label, panel, select


class MainWindow(QMainWindow):
    journal_ready = Signal(object)
    events_ready = Signal(object)
    probe_ready = Signal(object, str)

    def __init__(self, root, settings, repository, runtime):
        super().__init__()
        self.root, self.settings, self.repo, self.runtime = root, settings, repository, runtime
        self.config = root / "settings.json"
        self.journals = root / "recovery"
        self.detail_id = self.last_id = None
        self.last_result = ""
        self.quitting = self._building = self._saving = False
        self._record_dialog = False
        self.event_request = 0
        self.event_task = None
        self.event_reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="Read macro")
        self.hook_ready = False
        self.backup_thread = None
        self.setWindowTitle("Super-Macros")
        self.setMinimumSize(780, 530)
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1330, screen.width() - 36), min(800, screen.height() - 52))
        self.overlay = Overlay()
        self._build()
        self.tray = Tray(self)
        self.runtime.command.connect(self.hot_command, Qt.ConnectionType.QueuedConnection)
        self.journal_ready.connect(self.recording_ready, Qt.ConnectionType.QueuedConnection)
        self.events_ready.connect(self.selected_events_ready, Qt.ConnectionType.QueuedConnection)
        self.runtime.recording_finished.connect(self.finish_recording, Qt.ConnectionType.QueuedConnection)
        self.runtime.error.connect(self.runtime_error, Qt.ConnectionType.QueuedConnection)
        self.runtime.task_done.connect(self.playback_done, Qt.ConnectionType.QueuedConnection)
        self.runtime.diagnostic.connect(self.log_diagnostic, Qt.ConnectionType.QueuedConnection)
        self.probe_ready.connect(self.show_probe, Qt.ConnectionType.QueuedConnection)
        self.clock = QTimer(self)
        self.clock.setInterval(70)
        self.clock.timeout.connect(self.tick)
        self.clock.start()
        self.backup_clock = QTimer(self)
        self.backup_clock.setInterval(15 * 60 * 1000)
        self.backup_clock.timeout.connect(self.maybe_backup)
        self.backup_clock.start()

    def startup(self):
        try:
            self.runtime.start()
            self.hook_ready = True
            self.configure()
        except (OSError, ValueError) as exc:
            self.notify(str(exc), True)
            if self.hook_ready:
                try:
                    panic = self.settings["hotkeys"].get("panic") or DEFAULTS["panic"]
                    self.runtime.hooks.configure(bindings({"panic": panic}))
                except (OSError, ValueError):
                    try:
                        self.runtime.hooks.configure(bindings({"panic": DEFAULTS["panic"]}))
                    except (OSError, ValueError) as failure:
                        self.hook_ready = False
                        self.notify(str(failure), True)
        self.maybe_backup()
        self.recover()

    def _build(self, scope=("all", None), preferred=None):
        self._building = True
        old = self.takeCentralWidget()
        if old:
            old.hide()
            old.deleteLater()
        self.detail_id = None
        self.event_request += 1
        self.setWindowIcon(style.icon("app", style.accent))
        central = QWidget()
        central.setObjectName("surface")
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(15, 11, 15, 13)
        outer.setSpacing(11)
        masthead = QHBoxLayout()
        logo = label()
        logo.setPixmap(style.icon("app", style.accent).pixmap(32, 32))
        masthead.addWidget(logo)
        masthead.addSpacing(3)
        masthead.addWidget(label("Super-Macros", "brand"))
        masthead.addStretch(1)
        file_button = QPushButton(tr("File  ▾", "Файл  ▾"))
        menu = QMenu(file_button)
        for en, ru, handler in (
            ("New macro…", "Новый макрос…", self.new_macro),
            ("New folder…", "Новая папка…", self.new_folder),
            ("Import JSON…", "Импорт JSON…", self.import_macros),
            ("Export selection…", "Экспорт выбранного…", self.export_macros),
            ("Recover recordings…", "Восстановить записи…", lambda: self.recover(True)),
            ("Open data folder", "Открыть папку данных", self.open_folder),
            ("Quit", "Выход", self.exit_app),
        ):
            menu.addAction(tr(en, ru), handler)
        file_button.setMenu(menu)
        masthead.addWidget(file_button)
        outer.addLayout(masthead)

        master = QSplitter(Qt.Orientation.Horizontal)
        master.setChildrenCollapsible(False)
        master.setHandleWidth(9)
        self.sidebar = Sidebar()
        navigation = panel()
        nav = QVBoxLayout(navigation)
        nav.setContentsMargins(8, 11, 8, 8)
        nav.setSpacing(7)
        nav.addWidget(label(tr("Library", "Библиотека"), "subheading"))
        nav.addWidget(self.sidebar, 1)
        nav.addWidget(button(tr("+ Folder", "+ Папка"), self.new_folder))
        master.addWidget(navigation)

        self.workspace = QStackedWidget()
        content = QSplitter(Qt.Orientation.Horizontal)
        content.setChildrenCollapsible(False)
        content.setHandleWidth(9)
        library = panel()
        table_box = QVBoxLayout(library)
        table_box.setContentsMargins(12, 11, 12, 10)
        table_box.setSpacing(8)
        head = QHBoxLayout()
        self.library_title = label("", "heading")
        self.library_title.setMinimumWidth(0)
        head.addWidget(self.library_title, 1)
        self.new_button = button(tr("+ Macro", "+ Макрос"), self.new_macro, "primary")
        head.addWidget(self.new_button)
        table_box.addLayout(head)
        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText(tr("Search names, tags, notes", "Поиск по названию, тегам, описанию"))
        self.sort = QComboBox()
        for en, ru, key in (
            ("Newest", "Новые", "new"), ("Name", "Имя", "name"), ("Duration", "Длина", "duration"),
            ("Events", "События", "events"), ("Recent activity", "Активность", "recent"),
        ):
            self.sort.addItem(tr(en, ru), key)
        filters.addWidget(self.search, 1)
        filters.addWidget(self.sort)
        table_box.addLayout(filters)
        self.table = LibraryTable()
        table_box.addWidget(self.table, 1)
        self.library_count = label("", "muted")
        table_box.addWidget(self.library_count)
        content.addWidget(library)

        self.details = panel()
        self.details.setMinimumWidth(250)
        detail_layout = QVBoxLayout(self.details)
        detail_layout.setContentsMargins(12, 10, 12, 10)
        self.detail_stack = QStackedWidget()
        detail_layout.addWidget(self.detail_stack)
        empty = QWidget()
        empty_layout = QVBoxLayout(empty)
        self.empty_detail = label(tr("Select a macro", "Выберите макрос"), "muted")
        self.empty_detail.setAlignment(ALIGN.AlignCenter)
        empty_layout.addWidget(self.empty_detail)
        self.detail_stack.addWidget(empty)
        self.tabs = QTabWidget()
        self.detail_stack.addWidget(self.tabs)
        self.tabs.addTab(self._overview(), tr("Overview", "Сводка"))
        self.editor = Editor(self.save_events, self.notify, self.merge_source)
        self.tabs.addTab(self.editor, tr("Events", "События"))
        advanced = QWidget()
        advanced_layout = QVBoxLayout(advanced)
        advanced_layout.addWidget(label(tr("Advanced Playback", "Расширенное воспроизведение"), "subheading"))
        self.target_status = label("", "muted")
        self.target_status.setWordWrap(True)
        advanced_layout.addWidget(self.target_status)
        advanced_layout.addWidget(button(tr("Settings and target…", "Настройки и выбор цели…"), self.macro_advanced))
        advanced_layout.addStretch()
        self.tabs.addTab(advanced, tr("Advanced", "Расширенные"))
        content.addWidget(self.details)
        content.setStretchFactor(0, 5)
        content.setStretchFactor(1, 4)
        content.setSizes([515, 460])
        self.workspace.addWidget(content)
        self.settings_page = SettingsPage(self.settings, self.repo.path.parent, self.apply_settings,
                                          self.backup_dialog, self.edit_advanced)
        self.workspace.addWidget(self.settings_page)
        self.tasks_panel = TaskPanel(self.runtime)
        self.workspace.addWidget(self.tasks_panel)
        self.diagnostics_panel = Diagnostics(self.root)
        self.workspace.addWidget(self.diagnostics_panel)
        master.addWidget(self.workspace)
        master.setStretchFactor(0, 0)
        master.setStretchFactor(1, 1)
        master.setSizes([183, 1115])
        outer.addWidget(master, 1)
        outer.addWidget(self._transport())
        self.toast = Toast(central)

        self.search_timer = QTimer(central, singleShot=True)
        self.search_timer.setInterval(115)
        self.search_timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda: self.search_timer.start())
        self.sort.currentIndexChanged.connect(lambda: self.refresh())
        self.sidebar.currentItemChanged.connect(self.scope_changed)
        self.sidebar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.sidebar.customContextMenuRequested.connect(self.folder_menu)
        self.sidebar.moved.connect(self.move_macros)
        self.sidebar.folder_moved.connect(self.move_folder)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.macro_menu)
        self.table.selectionModel().selectionChanged.connect(lambda *_: self.change_detail())
        self.table.selectionModel().currentChanged.connect(lambda *_: self.change_detail())
        self.table.doubleClicked.connect(lambda index: self.tabs.setCurrentIndex(1) if self.detail_id else None)
        for keys, handler in (("Delete", self.trash), ("Ctrl+C", self.copy), ("Ctrl+V", self.paste), ("F2", self.rename)):
            shortcut = QShortcut(QKeySequence(keys), self.table)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(handler)
        self.sidebar.populate(self.repo.folders(), scope)
        self._building = False
        self.scope_changed(preferred=preferred)

    def _overview(self):
        container = QScrollArea()
        container.setWidgetResizable(True)
        container.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        contents = QWidget()
        contents.setObjectName("detailBody")
        box = QVBoxLayout(contents)
        box.setContentsMargins(9, 8, 9, 8)
        box.setSpacing(9)
        self.macro_title = label("", "subheading")
        self.macro_title.setWordWrap(True)
        box.addWidget(self.macro_title)
        self.macro_stats = label("", "muted")
        box.addWidget(self.macro_stats)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.tags = QLineEdit()
        self.tags.setMaxLength(2048)
        self.tags.setPlaceholderText(tr("Separate with commas", "Через запятую"))
        self.description = QPlainTextEdit()
        self.description.setMaximumHeight(74)
        self.description.setPlaceholderText(tr("Add a note", "Добавить описание"))
        self.hotkey = QLineEdit()
        self.hotkey.setPlaceholderText("Ctrl+Shift+F10")
        self.hotkey.setMaxLength(80)
        self.color = QComboBox()
        self.color.addItem(tr("None", "Без метки"), "")
        for names, color in zip(ACCENTS, COLORS[1:]):
            self.color.addItem(tr(*names), color)
        for names, widget in (
            (("Tags", "Теги"), self.tags), (("Notes", "Описание"), self.description),
            (("Color", "Цвет"), self.color), (("Hotkey", "Горячая клавиша"), self.hotkey),
        ):
            form.addRow(tr(*names), widget)
        box.addLayout(form)
        self.favorite_button = button(tr("Toggle favorite", "Избранное"), self.favorite, icon="star")
        self.favorite_button.setCheckable(True)
        box.addWidget(self.favorite_button)
        box.addSpacing(5)
        box.addWidget(label(tr("Playback", "Воспроизведение"), "subheading"))
        self.options = OptionsForm(PlaybackOptions(), self.save_options)
        box.addWidget(self.options)
        self.diagnostic = label(self.last_result, "muted")
        self.diagnostic.setWordWrap(True)
        box.addWidget(self.diagnostic)
        box.addStretch()
        self.details_timer = QTimer(container, singleShot=True)
        self.details_timer.setInterval(350)
        self.details_timer.timeout.connect(self.save_metadata)
        self.tags.editingFinished.connect(self.save_metadata)
        self.description.textChanged.connect(lambda: self.details_timer.start() if not self._saving else None)
        self.hotkey.editingFinished.connect(self.save_hotkey)
        self.color.activated.connect(self.save_metadata)
        container.setWidget(contents)
        return container

    def _transport(self):
        bar = panel("transport")
        row = QHBoxLayout(bar)
        row.setContentsMargins(11, 8, 11, 8)
        row.setSpacing(8)
        self.record_button = button(tr("Record", "Запись"), self.toggle_record, "record")
        self.record_button.setIcon(style.icon("record", "#ec7688"))
        self.play_button = button(tr("Play", "Пуск"), self.play_selected, "primary")
        self.play_button.setIcon(style.icon("play", style.ink(style.accent)))
        self.pause_button = button(tr("Pause", "Пауза"), self.runtime.tasks.pause_all, icon="pause")
        self.stop_button = button(tr("Stop", "Стоп"), self.runtime.tasks.stop_all, icon="stop")
        for control in (self.record_button, self.play_button, self.pause_button, self.stop_button):
            control.setIconSize(QSize(16, 16))
            row.addWidget(control)
        row.addSpacing(4)
        status = QVBoxLayout()
        status.setSpacing(4)
        self.status = label("", "status")
        self.status.setMinimumWidth(213)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        status.addWidget(self.status)
        status.addWidget(self.progress)
        row.addLayout(status, 1)
        return bar


    def notify(self, text, error=False):
        if self.quitting or (not error and not self.settings["notifications"]):
            return
        if self.isVisible() and not self.isMinimized():
            self.toast.display(text)
        elif hasattr(self, "tray") and self.tray.isVisible():
            icon = self.tray.MessageIcon.Warning if error else self.tray.MessageIcon.Information
            self.tray.showMessage("Super-Macros", text, icon, 4500)

    def runtime_error(self, message):
        self.notify(message, True)
        if self.runtime.recorder.thread and not self.runtime.recorder.active:
            self.finish_recording()

    def reveal(self):
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def scope_changed(self, *args, preferred=None):
        if self._building:
            return
        scope, _ = self.sidebar.scope()
        if scope in ("settings", "tasks", "diagnostics"):
            self.save_metadata()
            self.editor.flush()
            self.workspace.setCurrentIndex({"settings": 1, "tasks": 2, "diagnostics": 3}[scope])
            return
        self.workspace.setCurrentIndex(0)
        self.refresh(preferred)

    def refresh(self, preferred=None):
        if self._building or self.workspace.currentIndex() != 0:
            return
        scope, folder = self.sidebar.scope()
        self.library_title.setText(self.sidebar.currentItem().text(0))
        wanted = preferred if preferred is not None else self.table.selected()
        items = self.repo.list(scope, self.search.text(), self.sort.currentData(), folder)
        self._building = True
        chosen = []
        if preferred is None:
            selection = set(self.table.ids())
            chosen = [row for row, item in enumerate(items) if item.id in selection]
        row = next((row for row, macro in enumerate(items) if macro.id == wanted), -1)
        self.table.macros.reset_items(items)
        if row < 0 and items:
            row = 0
        if row >= 0:
            model = self.table.macros
            selection = self.table.selectionModel()
            flags = QItemSelectionModel.SelectionFlag
            for index in chosen or [row]:
                selection.select(model.index(index, 0), flags.Select | flags.Rows)
            selection.setCurrentIndex(model.index(row, 0), flags.NoUpdate)
            if preferred is not None:
                self.table.scrollTo(model.index(row, 0))
        self._building = False
        count = len(items)
        self.library_count.setText(tr(f"Macros · {count}", f"Макросов · {count}") if items else
                                   tr("No macros in this view", "В этом разделе пока нет макросов"))
        self.new_button.setEnabled(scope != "trash")
        self.change_detail()

    def change_detail(self):
        if self._building:
            return
        wanted = self.table.selected()
        if wanted == self.detail_id:
            return
        self.save_metadata()
        if not self.editor.flush():
            return
        macro = self.repo.macro(wanted) if wanted is not None else None
        self.detail_id = wanted
        self.event_request += 1
        if self.event_task:
            self.event_task.cancel()
        if macro is None or macro.deleted:
            self.detail_stack.setCurrentIndex(0)
            self.empty_detail.setText(tr("Restore this macro to edit it", "Восстановите макрос для редактирования")
                                      if macro else tr("Select a macro", "Выберите макрос"))
            self.editor.load(None, [])
            return
        if macro.count >= 25_000:
            self.editor.load(None, [])
            self.detail_stack.setCurrentIndex(0)
            self.empty_detail.setText(tr("Loading events…", "Загрузка событий…"))
            path, request = self.repo.path, self.event_request

            def read():
                try:
                    result = request, wanted, Repository.read_events(path, wanted), ""
                except Exception as exc:
                    result = request, wanted, [], str(exc)
                self.events_ready.emit(result)

            self.event_task = self.event_reader.submit(read)
            return
        try:
            events = self.repo.events(wanted)
        except (ValueError, OSError) as exc:
            self.notify(str(exc), True)
            self.detail_stack.setCurrentIndex(0)
            self.editor.load(None, [])
            return
        self.show_details(macro, events)

    def selected_events_ready(self, result):
        request, identity, events, error = result
        if self.quitting or request != self.event_request or identity != self.detail_id:
            return
        if error:
            self.empty_detail.setText(tr("Could not load events", "Не удалось загрузить события"))
            self.notify(error, True)
            return
        macro = self.active_macro()
        if macro:
            self.show_details(macro, events)

    def show_details(self, macro, events):
        self.detail_stack.setCurrentIndex(1)
        self.editor.load(macro.id, events)
        self._saving = True
        self.tags.setText(macro.tags)
        self.description.setPlainText(macro.description)
        self.hotkey.setText(macro.hotkey)
        select(self.color, macro.color)
        self.options.set_options(macro.options)
        self.populate_detail(macro)
        self._saving = False

    def populate_detail(self, macro):
        self.macro_title.setText(macro.name)
        self.macro_stats.setText(tr(f"{macro.count} events  ·  {duration_text(macro.duration)}",
                                    f"Событий: {macro.count}  ·  {duration_text(macro.duration)}"))
        self.favorite_button.setChecked(bool(macro.favorite))
        self.favorite_button.setText(tr("Remove from favorites", "Убрать из избранного") if macro.favorite else
                                     tr("Add to favorites", "В избранное"))
        self.target_status.setText(f"{tr(*MODES[macro.options.advanced.mode])}\n{describe_target(macro.options.advanced.target)}")

    def edit_advanced(self, options):
        dialog = AdvancedDialog(self, options, self.probe_target, self.test_target)
        return dialog.result_options if dialog.exec() else None

    def macro_advanced(self):
        macro = self.active_macro()
        if macro:
            result = self.edit_advanced(self.options.value().advanced)
            if result is not None:
                options = replace(self.options.value(), advanced=result)
                if self.update_macro(macro.id, options=options):
                    self.options.set_options(options)

    def probe_target(self, options, callback):
        callback(tr("Checking target…", "Проверяется целевое окно…"))
        language = style.language

        def run():
            try:
                target = resolve(options.target)
                deliver(target.hwnd, 0, timeout=min(1000, options.timeout_ms))
                state = "minimized" if minimized(target.window.hwnd) else target.window.state
                message = (
                    f"{target.window.process} · HWND 0x{target.hwnd:X} · {state}. "
                    "WM_NULL answered. Input handling is unverified." if language == "en" else
                    f"{target.window.process} · HWND 0x{target.hwnd:X} · {state}. "
                    "Окно ответило на WM_NULL. Обработка ввода не подтверждена."
                )
                if options.target.has_element:
                    with automation.automation(min(3000, options.timeout_ms)) as (client, module):
                        root = client.ElementFromHandle(target.hwnd)
                        item = automation.find_element(client, root, options.target)
                        patterns = [kind for kind in automation.PATTERNS if automation.pattern(item, module, kind)]
                    message += f" UIA: {', '.join(patterns) or '—'}"
            except Exception as exc:
                message = str(exc)
            self.runtime.diagnostic.emit(time(), "probe", describe_target(options.target), message)
            self.probe_ready.emit(callback, message)

        Thread(target=run, daemon=True, name="Probe target").start()

    def show_probe(self, callback, message):
        try:
            callback(message)
        except RuntimeError:
            pass

    def test_target(self, options):
        if not options.target:
            self.notify(tr("Choose a target application.", "Выберите целевое приложение."), True)
            return
        text, ok = QInputDialog.getText(QApplication.activeModalWidget() or self,
                                       tr("Send test text", "Отправить тестовый текст"),
                                       tr("The text will be sent to the selected control.", "Текст будет отправлен выбранному элементу."))
        if ok and text:
            try:
                mode = "background" if options.mode == "global" else options.mode
                advanced = replace(options, mode=mode, activate=False)
                self.runtime.play([Event(0, "text", text=text)], PlaybackOptions(lead_ms=0, advanced=advanced),
                                  name=tr("Compatibility test", "Проверка совместимости"))
            except (RuntimeError, ValueError, OSError) as exc:
                self.notify(str(exc), True)

    def log_diagnostic(self, stamp, identity, name, message):
        self.diagnostics_panel.add(stamp, identity, name, message)

    def active_macro(self):
        macro = self.repo.macro(self.detail_id) if self.detail_id else None
        return macro if macro and not macro.deleted else None

    def save_metadata(self, *args):
        if self._saving:
            return
        self.details_timer.stop()
        if self.editor.macro_id != self.detail_id:
            return
        macro = self.active_macro()
        if macro:
            changes = {"tags": self.tags.text(), "description": self.description.toPlainText(), "color": self.color.currentData()}
            if any(getattr(macro, key) != value for key, value in changes.items()):
                self.update_macro(macro.id, **changes)

    def update_macro(self, macro_id, **changes):
        try:
            with self.repo.transaction():
                self.repo.update(macro_id, **changes)
            macro = self.repo.macro(macro_id)
            self.table.macros.update_item(macro)
            if self.detail_id == macro_id:
                self.populate_detail(macro)
            return True
        except Exception as exc:
            self.notify(str(exc), True)
            return False

    def save_events(self, macro_id, events):
        try:
            with self.repo.transaction():
                self.repo.save_events(macro_id, events)
            macro = self.repo.macro(macro_id)
            self.table.macros.update_item(macro)
            if self.detail_id == macro_id:
                self.populate_detail(macro)
            return True
        except Exception as exc:
            self.notify(str(exc), True)
            return False

    def save_options(self, *args):
        if self.editor.macro_id != self.detail_id:
            return
        macro = self.active_macro()
        if macro and self.options.value() != macro.options:
            self.update_macro(macro.id, options=self.options.value())

    def configure(self, settings=None, repo=None):
        settings = self.settings if settings is None else settings
        repo = self.repo if repo is None else repo
        if not settings["hotkeys"].get("panic", "").strip():
            raise ValueError(tr("Assign an emergency stop hotkey.", "Назначьте клавиши аварийной остановки."))
        keys = bindings(settings["hotkeys"] | repo.hotkeys())
        if self.hook_ready:
            self.runtime.hooks.configure(keys)

    def save_hotkey(self):
        if self._saving or self.editor.macro_id != self.detail_id:
            return
        macro = self.active_macro()
        value = self.hotkey.text().strip()
        if not macro or value == macro.hotkey:
            return
        try:
            with self.repo.transaction():
                self.repo.update(macro.id, hotkey=value)
                self.configure()
            self.table.macros.update_item(self.repo.macro(macro.id))
        except Exception as exc:
            self.hotkey.setText(macro.hotkey)
            self.notify(str(exc), True)

    def apply_settings(self, settings):
        self.save_metadata()
        if not self.editor.flush():
            return
        original = self.repo
        preferred = self.detail_id
        target = database_path(self.root, settings)
        candidate = None
        try:
            if target != original.path:
                if self.runtime.recorder.thread or self.runtime.tasks.busy():
                    raise ValueError(tr("Finish recording or playback before moving data.",
                                        "Завершите запись или воспроизведение перед переносом данных."))
                if target.exists():
                    if not self.confirm(tr("Open existing library?", "Открыть существующую библиотеку?"),
                                        tr("The selected directory contains a database. Open it and keep the current database in its directory.",
                                           "В выбранной папке уже есть база. Открыть её и сохранить текущую базу в исходной папке?")):
                        return
                    preferred = None
                else:
                    snapshot(original.path, target)
                candidate = Repository(target)
            self.configure(settings, candidate or original)
            try:
                save_preferences(self.config, settings)
            except OSError:
                self.configure()
                raise
        except Exception as exc:
            if candidate:
                candidate.close()
            self.notify(str(exc), True)
            return
        if candidate:
            self.repo = candidate
            original.close()
        self.settings = settings
        style.apply(QApplication.instance(), settings)
        self._build(preferred=preferred)
        self.sidebar.setCurrentItem(self.sidebar.nodes[("settings", None)])
        self.tray.rebuild()
        self.maybe_backup()
        self.notify(tr("Settings saved", "Настройки сохранены"))

    def maybe_backup(self):
        if not self.settings["backups"] or (self.backup_thread and self.backup_thread.is_alive()):
            return
        path = self.repo.path

        def run():
            try:
                daily_backup(path)
            except Exception as exc:
                self.runtime.error.emit(str(exc))

        self.backup_thread = Thread(target=run, daemon=True, name="SQLite backup")
        self.backup_thread.start()

    def backup_dialog(self):
        if not self.editor.flush():
            return
        path, _ = QFileDialog.getSaveFileName(self, tr("Save SQLite backup", "Сохранить резервную копию SQLite"),
                                               "Super-Macros-backup.sqlite3", "SQLite (*.sqlite3)")
        if path:
            try:
                if Path(path).resolve() == self.repo.path:
                    raise ValueError(tr("Choose a different file for the backup.", "Выберите другой файл для резервной копии."))
                snapshot(self.repo.path, path, replace=True)
                self.notify(tr("Backup saved", "Резервная копия сохранена"))
            except Exception as exc:
                self.notify(str(exc), True)

    def open_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.repo.path.parent)))

    def current_folder(self):
        scope, folder = self.sidebar.scope()
        return folder if scope == "folder" else None

    def new_macro(self, checked=False, events=(), journal=None, default=None):
        dialog = NameDialog(self, tr("Save recording", "Сохранить запись") if journal else tr("New macro", "Новый макрос"),
                            default or tr("New macro", "Новый макрос"), folder_combo(self.repo, self.current_folder()))
        if not dialog.exec():
            return False
        try:
            folder = dialog.folders.currentData()
            with self.repo.transaction():
                options = (recorded_options(journal) if journal else None) or PlaybackOptions(**self.settings["playback"])
                identifier = self.repo.create(dialog.name.text(), events, folder, options,
                                              journal=journal.name if journal else None)
            if journal:
                journal.unlink(missing_ok=True)
            self.last_id = identifier
            scope = ("folder", folder) if folder else ("all", None)
            self.sidebar.populate(self.repo.folders(), scope)
            self.search.clear()
            self.scope_changed(preferred=identifier)
            self.tabs.setCurrentIndex(0 if journal else 1)
            self.notify(tr("Macro saved", "Макрос сохранён"))
            return True
        except Exception as exc:
            self.notify(str(exc), True)
            return False

    def new_folder(self, *args):
        dialog = NameDialog(self, tr("New folder", "Новая папка"), tr("New folder", "Новая папка"),
                            folder_combo(self.repo, self.current_folder()))
        if dialog.exec():
            try:
                with self.repo.transaction():
                    identity = self.repo.folder(dialog.name.text(), dialog.folders.currentData())
                self.sidebar.populate(self.repo.folders(), ("folder", identity))
                self.scope_changed()
            except Exception as exc:
                self.notify(str(exc), True)

    def folder_menu(self, point):
        item = self.sidebar.itemAt(point)
        if not item:
            return
        self.sidebar.setCurrentItem(item)
        kind, identifier = self.sidebar.scope()
        if kind not in ("folder", "folders", "all"):
            return
        menu = QMenu(self)
        menu.addAction(tr("New folder…", "Новая папка…"), self.new_folder)
        if kind == "folder":
            menu.addAction(tr("Rename…", "Переименовать…"), lambda: self.rename_folder(identifier, item.text(0)))
            menu.addAction(tr("Move to folder…", "Переместить в папку…"), lambda: self.choose_folder(
                lambda parent: self.move_folder(identifier, parent), exclude=identifier))
            menu.addAction(tr("Remove folder…", "Удалить папку…"), lambda: self.remove_folder(identifier))
        menu.exec(self.sidebar.viewport().mapToGlobal(point))
        menu.deleteLater()

    def rename_folder(self, folder, name):
        dialog = NameDialog(self, tr("Rename folder", "Переименовать папку"), name)
        if dialog.exec():
            try:
                with self.repo.transaction():
                    self.repo.folder(dialog.name.text(), folder_id=folder)
                self.sidebar.populate(self.repo.folders(), ("folder", folder))
                self.scope_changed()
            except Exception as exc:
                self.notify(str(exc), True)

    def remove_folder(self, folder):
        if not self.confirm(tr("Remove this folder?", "Удалить папку?"),
                            tr("Its macros and subfolders will move to the parent folder.",
                               "Макросы и вложенные папки будут перенесены в родительскую папку.")):
            return
        try:
            with self.repo.transaction():
                self.repo.remove_folder(folder)
            self.sidebar.populate(self.repo.folders(), ("all", None))
            self.scope_changed()
        except Exception as exc:
            self.notify(str(exc), True)

    def move_folder(self, folder, parent):
        try:
            with self.repo.transaction():
                self.repo.move_folder(folder, parent)
            self.sidebar.populate(self.repo.folders(), ("folder", folder))
            self.scope_changed()
        except Exception as exc:
            self.notify(str(exc), True)

    def choose_folder(self, callback, exclude=None):
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("Move to folder", "Переместить в папку"))
        form = QFormLayout(dialog)
        form.setContentsMargins(18, 18, 18, 18)
        folders = folder_combo(self.repo, exclude=exclude)
        form.addRow(tr("Destination", "Папка назначения"), folders)
        form.addRow(dialog_buttons(dialog))
        dialog.setMinimumWidth(360)
        if dialog.exec():
            callback(folders.currentData())

    def move_macros(self, ids, folder):
        try:
            with self.repo.transaction():
                for identity in ids:
                    self.repo.update(identity, folder=folder)
            self.refresh()
            self.notify(tr("Macros moved", "Макросы перемещены"))
        except Exception as exc:
            self.notify(str(exc), True)


    def macro_menu(self, point):
        ids = self.table.ids()
        menu = QMenu(self)
        if self.sidebar.scope()[0] == "trash":
            if ids:
                menu.addAction(tr("Restore", "Восстановить"), self.restore)
                menu.addAction(tr("Delete permanently…", "Удалить навсегда…"), self.permanent_delete)
        else:
            if ids:
                for en, ru, function in (
                    ("Play selected", "Воспроизвести", self.play_selected), ("Rename…", "Переименовать…", self.rename),
                    ("Duplicate", "Дублировать", self.duplicate), ("Copy", "Копировать", self.copy),
                    ("Toggle favorites", "Переключить избранное", self.favorite),
                    ("Move…", "Переместить…", lambda: self.choose_folder(lambda folder: self.move_macros(ids, folder))),
                    ("Export JSON…", "Экспорт JSON…", self.export_macros), ("Move to trash", "В корзину", self.trash),
                ):
                    menu.addAction(tr(en, ru), function)
            menu.addAction(tr("Paste macros", "Вставить макросы"), self.paste)
            menu.addAction(tr("Import JSON…", "Импорт JSON…"), self.import_macros)
        if not menu.isEmpty():
            menu.exec(self.table.viewport().mapToGlobal(point))
        menu.deleteLater()

    def rename(self):
        macro = self.active_macro()
        if macro:
            dialog = NameDialog(self, tr("Rename macro", "Переименовать макрос"), macro.name)
            if dialog.exec() and self.update_macro(macro.id, name=dialog.name.text()):
                self.refresh(macro.id)

    def duplicate(self):
        ids = self.table.ids()
        if not ids or not self.editor.flush():
            return
        try:
            with self.repo.transaction():
                for identity in ids:
                    macro = self.repo.macro(identity)
                    suffix = tr(" (copy)", " (копия)")
                    identifier = self.repo.duplicate(identity, macro.name[:160 - len(suffix)] + suffix)
            self.refresh(identifier)
        except Exception as exc:
            self.notify(str(exc), True)

    def favorite(self):
        ids = self.table.ids()
        if not ids:
            return
        try:
            with self.repo.transaction():
                macros = [self.repo.macro(identity) for identity in ids]
                new_value = not all(macro.favorite for macro in macros)
                for macro in macros:
                    if not macro.deleted:
                        self.repo.update(macro.id, favorite=new_value)
            self.refresh()
            macro = self.active_macro()
            if macro:
                self.populate_detail(macro)
        except Exception as exc:
            self.notify(str(exc), True)

    def trash(self):
        ids = self.table.ids()
        if not ids or self.sidebar.scope()[0] == "trash" or not self.editor.flush():
            return
        try:
            self.save_metadata()
            with self.repo.transaction():
                for identity in ids:
                    self.repo.update(identity, deleted=time_ns())
                self.configure()
            self.refresh()
            self.notify(tr("Moved to trash", "Перемещено в корзину"))
        except Exception as exc:
            self.notify(str(exc), True)

    def restore(self):
        ids = self.table.ids()
        if not ids:
            return
        cleared = 0
        try:
            with self.repo.transaction():
                for identity in ids:
                    self.repo.update(identity, deleted=None)
                    try:
                        self.configure()
                    except ValueError:
                        self.repo.update(identity, hotkey="")
                        cleared += 1
                        self.configure()
            self.refresh()
            self.notify(tr(f"Restored · Hotkey conflicts cleared: {cleared}",
                           f"Восстановлено · Снято конфликтующих комбинаций: {cleared}") if cleared else
                        tr("Macros restored", "Макросы восстановлены"))
        except Exception as exc:
            self.notify(str(exc), True)

    def confirm(self, title, text):
        box = QMessageBox(QMessageBox.Icon.Question, title, text, parent=self)
        yes = box.addButton(tr("Continue", "Продолжить"), QMessageBox.ButtonRole.AcceptRole)
        no = box.addButton(tr("Cancel", "Отмена"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(no)
        box.exec()
        return box.clickedButton() is yes

    def permanent_delete(self):
        ids = self.table.ids()
        if ids and self.confirm(tr("Delete permanently?", "Удалить навсегда?"),
                                tr(f"Selected macros: {len(ids)}", f"Выбрано макросов: {len(ids)}")):
            try:
                with self.repo.transaction():
                    for identity in ids:
                        self.repo.delete(identity)
                self.refresh()
            except Exception as exc:
                self.notify(str(exc), True)

    def copy(self):
        ids = self.table.ids()
        if not ids or not self.editor.flush():
            return
        try:
            QApplication.clipboard().setText(json.dumps(document(self.repo, ids), ensure_ascii=False))
            self.notify(tr("Macros copied", "Макросы скопированы"))
        except Exception as exc:
            self.notify(str(exc), True)

    def paste(self):
        try:
            self.receive_macros(parse_document(QApplication.clipboard().text()))
        except Exception as exc:
            self.notify(str(exc), True)

    def import_macros(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("Import macros", "Импорт макросов"), "", "JSON (*.json)")
        if path:
            try:
                self.receive_macros(import_file(path), restore_hotkeys=True)
            except Exception as exc:
                self.notify(str(exc), True)

    def receive_macros(self, macros, restore_hotkeys=False):
        if not macros or not self.editor.flush():
            return
        folder = self.current_folder()
        count = 0
        cleared = 0
        try:
            with self.repo.transaction():
                for macro in macros:
                    hotkey = macro["hotkey"] if restore_hotkeys else ""
                    identifier = self.repo.create(**(macro | {"hotkey": hotkey}), folder=folder)
                    if hotkey:
                        try:
                            self.configure()
                        except ValueError:
                            self.repo.update(identifier, hotkey="")
                            cleared += 1
                    count += 1
                self.configure()
        except Exception:
            self.configure()
            raise
        self.sidebar.populate(self.repo.folders(), ("folder", folder) if folder else ("all", None))
        self.search.clear()
        self.scope_changed(preferred=identifier)
        text = tr(f"Macros imported: {count}", f"Добавлено макросов: {count}")
        if cleared:
            text += tr(f" · Hotkeys cleared: {cleared}", f" · Снято комбинаций: {cleared}")
        self.notify(text)

    def export_macros(self):
        ids = self.table.ids()
        if not ids or not self.editor.flush():
            return
        path, _ = QFileDialog.getSaveFileName(self, tr("Export macros", "Экспорт макросов"), "Super-Macros.json", "JSON (*.json)")
        if path:
            try:
                output = Path(path)
                export_file(output if output.suffix else output.with_suffix(".json"), document(self.repo, ids))
                self.notify(tr("Export saved", "Экспорт сохранён"))
            except Exception as exc:
                self.notify(str(exc), True)

    def merge_source(self, current):
        choices = {f"{macro.name}  ·  #{macro.id}": macro.id for macro in self.repo.list()
                   if macro.count and macro.id != current}
        if not choices:
            self.notify(tr("No other macros with events.", "Других макросов с событиями нет."))
            return []
        choice, ok = QInputDialog.getItem(self, tr("Append macro", "Объединить макросы"),
                                           tr("Macro to append", "Добавляемый макрос"), list(choices), editable=False)
        return self.repo.events(choices[choice]) if ok else []

    def toggle_record(self):
        if self.runtime.recorder.thread:
            self.finish_recording()
        else:
            self.begin_recording()

    def begin_recording(self):
        if not self.hook_ready or self.runtime.tasks.busy() or self.runtime.recorder.thread or self._record_dialog:
            return
        if QApplication.activeModalWidget():
            return
        if not any(self.settings[key] for key in ("keyboard", "mouse", "moves")):
            self.notify(tr("Enable at least one input source in settings.",
                           "Включите хотя бы один источник ввода в настройках."), True)
            return
        if not self.settings["privacy_seen"]:
            self.reveal()
            if not self.confirm(tr("Start global recording?", "Начать глобальную запись?"),
                                tr("A recording can contain passwords and other sensitive input. Use the recording settings to exclude apps.",
                                   "Запись может содержать пароли и другие конфиденциальные данные. Приложения можно исключить в настройках записи.")):
                return
            try:
                settings = self.settings | {"privacy_seen": True}
                save_preferences(self.config, settings)
                self.settings = settings
                self.settings_page.initial["privacy_seen"] = True
            except OSError as exc:
                self.notify(str(exc), True)
                return
        try:
            default = PlaybackOptions(**self.settings["playback"])
            macro = self.active_macro()
            options = macro.options if macro and macro.options.advanced.record_relative else default
            coordinates = RecordingCoordinates(options) if options.advanced.record_relative else None
            self.runtime.start_recording(self.journals, self.settings, coordinates)
            self.tick()
        except (OSError, RuntimeError, ValueError) as exc:
            self.notify(str(exc), True)

    def finish_recording(self):
        if not self.runtime.recorder.thread or self._record_dialog:
            return
        self._record_dialog = True
        self.runtime.recorder.stop_now()

        def run():
            try:
                path, events = self.runtime.recorder.finish()
                result = path, events, ""
            except Exception as exc:
                result = None, [], str(exc)
            self.journal_ready.emit(result)

        Thread(target=run, daemon=True, name="Read recording journal").start()

    def recording_ready(self, result):
        path, events, error = result
        try:
            if self.quitting:
                return
            if error:
                self.notify(error, True)
            elif path and events:
                self.reveal()
                if not self.new_macro(events=events, journal=path, default=tr("Recording", "Запись")):
                    self.notify(tr("Recording kept for recovery", "Запись оставлена для восстановления"))
            elif path:
                path.unlink(missing_ok=True)
                self.notify(tr("No events captured", "События не записаны"))
        except OSError as exc:
            self.notify(str(exc), True)
        finally:
            self._record_dialog = False

    def recover(self, explicit=False):
        if self.runtime.recorder.thread or self._record_dialog:
            return
        found = False
        for path in sorted(self.journals.glob("*.jsonl")):
            try:
                if self.repo.is_recovered(path.name):
                    path.unlink(missing_ok=True)
                    continue
                events = read_journal(path)
                if not events:
                    path.unlink(missing_ok=True)
                    continue
                found = True
                self.new_macro(events=events, journal=path, default=tr("Recovered recording", "Восстановленная запись"))
            except (OSError, ValueError, TypeError) as exc:
                found = True
                self.notify(str(exc), True)
        if explicit and not found:
            self.notify(tr("No recordings to recover", "Нет записей для восстановления"))

    def play_selected(self):
        identity = self.table.selected()
        if identity:
            self.play(identity)

    def play_last(self):
        identity = self.last_id
        macro = self.repo.macro(identity) if identity else None
        if not macro or macro.deleted or not macro.count:
            items = [item for item in self.repo.list(sort="recent") if item.count]
            identity = items[0].id if items else None
        if identity:
            self.play(identity)

    def play(self, identity):
        if (not self.hook_ready or self._record_dialog or self.runtime.recorder.thread or
                QApplication.activeModalWidget()):
            return
        try:
            macro = self.repo.macro(identity)
            if not macro or macro.deleted:
                return
            if self.editor.macro_id == identity:
                events = self.editor.events
            elif macro.count:
                path = self.repo.path

                def events():
                    return Repository.read_events(path, identity)
            else:
                events = ()
            if not events:
                self.notify(tr("Add events before playback.", "Добавьте события перед воспроизведением."), True)
                return
            self.runtime.play(events, macro.options, macro.id, macro.name)
            self.last_id = identity
            self.update_macro(identity, played=time_ns())
            self.tick()
        except (RuntimeError, ValueError, OSError) as exc:
            self.notify(str(exc), True)

    def hot_command(self, command):
        if command == "record":
            self.begin_recording()
        elif command == "play":
            self.play_selected()
        elif command.startswith("macro:"):
            self.play(int(command.split(":", 1)[1]))

    def playback_done(self, task, result):
        mean, maximum = result.mean_ns / 1e6, result.max_ns / 1e6
        self.last_result = tr(f"Last run · {result.count} events · mean {mean:.3f} ms · max {maximum:.3f} ms",
                              f"Последний запуск · событий: {result.count} · среднее {mean:.3f} мс · максимум {maximum:.3f} мс")
        self.diagnostic.setText(f"{task.name} · {self.last_result}")
        if result.error:
            self.notify(result.error, True)
        elif not result.stopped and task.mode == "background":
            self.notify(tr("Messages sent. Check the result in the target application.",
                           "Сообщения отправлены. Проверьте результат в целевом приложении."))
        else:
            self.notify(tr("Playback stopped", "Воспроизведение остановлено") if result.stopped else
                        tr("Playback complete", "Воспроизведение завершено"))
        self.tick()

    def tick(self):
        tasks = self.runtime.tasks.list()
        self.tasks_panel.update_tasks(tasks)
        running = bool(tasks)
        _, paused, elapsed, total, cycle = tasks[-1].player.snapshot() if tasks else (False, False, 0, None, 0)
        recorder = self.runtime.recorder
        recording = recorder.active
        color = style.accent
        if recording:
            stamp = elapsed_text(perf_counter_ns() - recorder.start_ns)
            text = tr(f"REC  {stamp}  ·  {recorder.count} events", f"ЗАПИСЬ  {stamp}  ·  {recorder.count} событий")
            color, progress = "#ec7688", 0
        elif len(tasks) > 1:
            text = tr(f"BACKGROUND  ·  {len(tasks)} tasks", f"ФОНОВЫЙ ВВОД  ·  Задач: {len(tasks)}")
            progress = 0
        elif running:
            heading = tr("PAUSED", "ПАУЗА") if paused else tr("PLAY", "ПУСК")
            if tasks[-1].mode != "global" and not paused:
                heading = tr("BACKGROUND", "ФОН")
            remain = "∞" if total is None else elapsed_text(total - elapsed)
            text = f"{heading}  {elapsed_text(elapsed)}  ·  −{remain}  ·  ↻ {cycle}"
            progress = min(1000, elapsed * 1000 // max(1, total)) if total else 0
        else:
            text = tr("READY", "ГОТОВО") if self.hook_ready else tr("INPUT UNAVAILABLE", "ВВОД НЕДОСТУПЕН")
            progress = 0
        self.status.setText(text)
        self.progress.setRange(0, 0) if running and total is None and not paused else self.progress.setRange(0, 1000)
        self.progress.setValue(progress)
        self.record_button.setText(tr("Finish", "Завершить") if recording else tr("Record", "Запись"))
        if self.record_button.property("active") != recording:
            self.record_button.setProperty("active", recording)
            self.record_button.style().unpolish(self.record_button)
            self.record_button.style().polish(self.record_button)
        self.pause_button.setText(tr("Resume", "Продолжить") if paused else tr("Pause", "Пауза"))
        self.record_button.setEnabled(self.hook_ready and not running and not self._record_dialog)
        mode = self.options.options.advanced.mode
        self.play_button.setEnabled(self.hook_ready and not recorder.thread and not self._record_dialog and
                                    self.detail_id is not None and self.editor.macro_id == self.detail_id and
                                    self.runtime.tasks.can_play(mode, self.detail_id))
        self.pause_button.setEnabled(running)
        self.stop_button.setEnabled(running)
        self.overlay.update_status(text, color, self.settings["overlay"] and (recording or running))

    def exit_app(self, *args):
        if self.quitting:
            return
        self.save_metadata()
        if not self.editor.flush():
            return
        if self.runtime.recorder.active and not self.confirm(
            tr("Exit during recording?", "Выйти во время записи?"),
            tr("The recording will be available for recovery on the next launch.",
               "Запись будет доступна для восстановления при следующем запуске."),
        ):
            return
        self.quitting = True
        self.clock.stop()
        self.backup_clock.stop()
        self.overlay.hide()
        self.tray.hide()
        self.runtime.shutdown()
        self.event_reader.shutdown(wait=False, cancel_futures=True)
        thread = self.runtime.recorder.thread
        if thread:
            thread.join()
        self.repo.close()
        QApplication.instance().quit()

    def closeEvent(self, event):
        if self.quitting:
            event.accept()
        else:
            event.ignore()
            if self.settings["tray"] and self.tray.isVisible():
                self.hide()
            else:
                self.exit_app()
