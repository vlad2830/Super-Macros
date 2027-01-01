from copy import deepcopy
from dataclasses import asdict, replace

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from app.core.events import PlaybackOptions
from app.core.hotkeys import DEFAULTS
from app.storage.repository import COLORS
from .style import tr
from .widgets import OptionsForm, button, label, panel, select

ACTIONS = {
    "record": ("Record / finish", "Запись / завершение"),
    "play": ("Play selection", "Воспроизвести выбранное"),
    "pause": ("Pause / resume", "Пауза / продолжение"),
    "stop": ("Stop playback", "Остановить воспроизведение"),
    "panic": ("Emergency stop", "Аварийная остановка"),
}
ACCENTS = (
    ("Violet", "Фиолетовый"), ("Mint", "Мятный"), ("Amber", "Янтарный"),
    ("Pink", "Розовый"), ("Blue", "Голубой"), ("Coral", "Коралловый"),
)


class SettingsPage(QWidget):
    def __init__(self, values, resolved_data, apply, backup, advanced_dialog):
        super().__init__()
        self.initial = deepcopy(values)
        self.fields = {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        head = QHBoxLayout()
        head.addWidget(label(tr("Settings", "Настройки"), "heading"))
        head.addStretch()
        head.addWidget(button(tr("Apply settings", "Применить"), lambda: apply(self.collect()), "primary"))
        outer.addLayout(head)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        contents = QWidget()
        layout = QVBoxLayout(contents)
        layout.setContentsMargins(0, 2, 8, 4)
        layout.setSpacing(12)

        def group(title):
            card = panel()
            body = QVBoxLayout(card)
            body.setContentsMargins(16, 13, 16, 13)
            body.addWidget(label(title, "subheading"))
            form = QFormLayout()
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
            body.addLayout(form)
            layout.addWidget(card)
            return form

        appearance = group(tr("Appearance and desktop", "Оформление и рабочий стол"))
        for key, title, labels in (
            ("theme", tr("Theme", "Тема"), ((tr("Dark", "Тёмная"), "dark"), (tr("Light", "Светлая"), "light"))),
            ("language", tr("Language", "Язык"), (("Русский", "ru"), ("English", "en"))),
            ("accent", tr("Accent", "Акцент"), tuple((tr(*name), color) for name, color in zip(ACCENTS, COLORS[1:]))),
        ):
            combo = QComboBox()
            for title_value, data in labels:
                combo.addItem(title_value, data)
            select(combo, values[key])
            appearance.addRow(title, combo)
            self.fields[key] = combo
        for key, names in (
            ("tray", ("Close to system tray", "Сворачивать в системный трей")),
            ("overlay", ("Floating status indicator", "Плавающий индикатор")),
            ("notifications", ("Popup notifications", "Всплывающие уведомления")),
        ):
            self.check(appearance, values, key, tr(*names))
        recording = group(tr("Recording and privacy", "Запись и конфиденциальность"))
        for key, names in (
            ("keyboard", ("Keyboard", "Клавиатура")), ("mouse", ("Mouse buttons and wheel", "Кнопки и колесо мыши")),
            ("moves", ("Cursor trajectory", "Траектория курсора")),
            ("raw_mouse", ("Relative mouse input for games (Raw Input)",
                           "Относительные движения мыши для игр (Raw Input)")),
        ):
            self.check(recording, values, key, tr(*names))
        interval = QSpinBox()
        interval.setRange(0, 250)
        interval.setSpecialValueText(tr("Every event", "Каждое событие"))
        interval.setSuffix(tr(" ms", " мс"))
        interval.setValue(values["mouse_interval"])
        self.fields["mouse_interval"] = interval
        recording.addRow(tr("Mouse sampling interval", "Интервал замеров движения мыши"), interval)
        exclusions = QLineEdit(values["exclusions"])
        exclusions.setPlaceholderText("example.exe; example2.exe")
        self.fields["exclusions"] = exclusions
        recording.addRow(tr("Excluded executables (;)", "Исключённые процессы (;)"), exclusions)
        note = label(tr("Recordings may contain passwords or other sensitive input. Exclusions match executable names.",
                        "Записи могут содержать пароли и другие конфиденциальные данные. Исключения задаются именами исполняемых файлов."), "muted")
        note.setWordWrap(True)
        recording.addRow(note)
        playback = group(tr("Default playback options", "Воспроизведение по умолчанию"))
        self.options = OptionsForm(PlaybackOptions(**values["playback"]))
        playback.addRow(self.options)

        def edit_advanced():
            options = self.options.value()
            advanced = advanced_dialog(options.advanced)
            if advanced is not None:
                self.options.set_options(replace(options, advanced=advanced))

        playback.addRow(button(tr("Advanced playback…", "Расширенное воспроизведение…"), edit_advanced))
        hotkeys = group(tr("Global hotkeys", "Глобальные горячие клавиши"))
        self.hotkeys = {}
        for key, title in ACTIONS.items():
            field = QLineEdit(values["hotkeys"].get(key, DEFAULTS[key]))
            field.setPlaceholderText("Ctrl+Shift+F8")
            self.hotkeys[key] = field
            hotkeys.addRow(tr(*title), field)
        hotkeys.addRow(button(tr("Reset hotkeys", "Сбросить горячие клавиши"), self.reset))
        storage = group(tr("Local storage", "Локальное хранилище"))
        row = QHBoxLayout()
        self.data = QLineEdit(values["data"])
        self.data.setPlaceholderText(str(resolved_data))
        row.addWidget(self.data, 1)
        row.addWidget(button(tr("Browse…", "Обзор…"), self.browse))
        storage.addRow(tr("Data directory", "Папка данных"), row)
        self.check(storage, values, "backups", tr("Daily backups", "Ежедневные резервные копии"))
        storage.addRow(button(tr("Back up now…", "Сохранить резервную копию…"), backup))
        layout.addStretch()
        scroll.setWidget(contents)
        outer.addWidget(scroll, 1)

    def check(self, form, values, key, text):
        widget = QCheckBox(text)
        widget.setChecked(values[key])
        self.fields[key] = widget
        form.addRow(widget)

    def collect(self):
        result = deepcopy(self.initial)
        for key, field in self.fields.items():
            if isinstance(field, QComboBox):
                result[key] = field.currentData()
            elif isinstance(field, QCheckBox):
                result[key] = field.isChecked()
            elif isinstance(field, QLineEdit):
                result[key] = field.text()
            else:
                result[key] = field.value()
        result["playback"] = asdict(self.options.value())
        result["hotkeys"] = {key: field.text().strip() for key, field in self.hotkeys.items()}
        result["data"] = self.data.text().strip()
        return result

    def browse(self):
        selected = QFileDialog.getExistingDirectory(self, tr("Select data directory", "Выберите папку данных"), self.data.text())
        if selected:
            self.data.setText(selected)

    def reset(self):
        for key, value in DEFAULTS.items():
            self.hotkeys[key].setText(value)
