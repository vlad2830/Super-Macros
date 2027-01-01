from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from . import style
from .style import tr


class Tray(QSystemTrayIcon):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.activated.connect(self.activate)
        self.rebuild()
        if self.isSystemTrayAvailable():
            self.show()

    def activate(self, reason):
        if reason in (self.ActivationReason.Trigger, self.ActivationReason.DoubleClick):
            self.window.reveal()

    def rebuild(self):
        self.setIcon(style.icon("app", style.accent))
        self.setToolTip("Super-Macros")
        old = self.contextMenu()
        menu = QMenu(self.window)
        for en, ru, handler in (
            ("Open Super-Macros", "Открыть Super-Macros", self.window.reveal),
            ("Start recording", "Начать запись", self.window.begin_recording),
            ("Stop recording", "Завершить запись", self.window.finish_recording),
            ("Play last macro", "Воспроизвести последний макрос", self.window.play_last),
            ("Stop playback", "Остановить воспроизведение", self.window.runtime.tasks.stop_all),
            ("Quit", "Выйти", self.window.exit_app),
        ):
            menu.addAction(tr(en, ru), handler)
        self.setContextMenu(menu)
        if old:
            old.deleteLater()
