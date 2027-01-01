from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QLineEdit
from PySide6.QtTest import QTest

from app.core.events import Event, PlaybackOptions
from app.core.runtime import Runtime
from app.core.windows import WindowsDevice, foreground
from app.services.preferences import DEFAULT
from app.storage.repository import Repository
from app.ui import style
from app.ui.advanced import AdvancedDialog
from app.core.advanced import AdvancedOptions, TargetSpec
from app.ui.widgets import select
from app.ui.main_window import MainWindow


class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.settings = deepcopy(DEFAULT)
        self.settings.update({"backups": False, "tray": False, "notifications": False, "overlay": False})
        self.settings["hotkeys"] = {
            action: f"Ctrl+Alt+Shift+F{index}"
            for index, action in enumerate(("record", "play", "pause", "stop", "panic"), 14)
        }
        self.repo = Repository(root / "macros.sqlite3")
        with self.repo.transaction():
            self.folder = self.repo.folder("Work")
            self.first = self.repo.create("Window actions", [Event(17, "move"), Event(171, "move")])
            self.second = self.repo.create("Key actions", [Event(27, "key_down", 65), Event(177, "key_up", 65)])
        style.apply(self.app, self.settings)
        self.runtime = Runtime()
        self.window = MainWindow(root, self.settings, self.repo, self.runtime)
        self.addCleanup(self.window.exit_app)

    def test_select_edit_undo_and_save(self):
        window = self.window
        window.refresh(self.first)
        self.assertEqual(window.detail_id, self.first)
        self.assertEqual(window.editor.model.rowCount(), 2)
        self.assertTrue(window.editor.edit_time(1, 5, "0.000000231"))
        self.assertEqual(window.editor.events[1].t_ns, 248)
        window.editor.undo()
        self.assertEqual(window.editor.events[1].t_ns, 171)
        window.editor.redo()
        self.assertTrue(window.editor.flush())
        self.assertEqual(self.repo.events(self.first)[1].t_ns, 248)

    def test_search_move_to_folder_trash_restore(self):
        window = self.window
        window.search.setText("Window")
        window.refresh()
        self.assertEqual(window.table.ids(), [self.first])
        window.move_macros([self.first], self.folder)
        window.sidebar.setCurrentItem(window.sidebar.nodes[("folder", self.folder)])
        self.assertEqual(window.table.selected(), self.first)
        window.trash()
        self.assertEqual(window.table.macros.rowCount(), 0)
        window.sidebar.setCurrentItem(window.sidebar.nodes[("trash", None)])
        window.restore()
        self.assertEqual(window.table.macros.rowCount(), 0)
        self.assertEqual(self.repo.macro(self.first).folder, self.folder)

    def test_switch_language_and_keep_selection(self):
        self.window.refresh(self.first)
        self.window.apply_settings(self.settings | {"language": "en", "theme": "light"})
        self.assertEqual(self.window.sidebar.scope(), ("settings", None))
        self.assertEqual(style.language, "en")
        self.assertEqual(self.window.detail_id, self.first)
        self.assertEqual(self.window.settings_page.fields["theme"].currentData(), "light")

    def test_advanced_dialog_applies_options_without_changing_basic_playback(self):
        self.window.refresh(self.first)
        destination = TargetSpec("notepad.exe", "Notepad")
        dialog = AdvancedDialog(self.window, AdvancedOptions(target=destination), lambda *_: None, lambda *_: None)
        select(dialog.mode, "background")
        select(dialog.method, "post")
        dialog.checks["reconnect"].setChecked(True)
        dialog.accept()
        self.assertEqual(dialog.result_options.mode, "background")
        self.assertEqual(dialog.result_options.method, "post")
        options = self.window.options.value()
        from dataclasses import replace

        updated = replace(options, advanced=dialog.result_options)
        self.window.options.set_options(updated)
        self.window.save_options()
        self.assertEqual(self.repo.macro(self.first).options, updated)

    def test_native_hooks_and_emergency_stop_independent_of_ui(self):
        self.runtime.start()
        self.window.hook_ready = True
        self.window.configure()
        self.assertEqual(set(self.runtime.hooks.keys.values()), {"record", "play", "pause", "stop", "panic"})
        # The 10-second lead avoids sending any input into the test desktop.
        self.runtime.play([Event(1, "key_down", 65)], PlaybackOptions(lead_ms=10_000))
        self.runtime._dispatch("panic")
        self.runtime.player.thread.join(1)
        self.assertFalse(self.runtime.player.thread.is_alive())
        self.assertFalse(self.runtime.player.snapshot()[0])

    def test_native_deadline_timer_can_be_interrupted(self):
        timer = WindowsDevice().deadline_timer()
        if timer is None:
            self.skipTest("High-resolution Windows timers are unavailable")
        try:
            timer.clear()
            timer.wait_ns(800_000)
            timer.wake()
            timer.wait_ns(2_000_000_000)
        finally:
            timer.close()

    def test_large_editor_load_does_not_replace_a_newer_selection(self):
        events = [Event(index * 127 + 1, "move", x=index) for index in range(25_000)]
        with self.repo.transaction():
            identity = self.repo.create("Large", events, tags="large only")
        self.window.refresh(identity)
        first_request = self.window.event_task
        self.window.refresh(self.first)
        first_request.result(timeout=5)
        self.app.processEvents()
        self.assertEqual(self.window.editor.macro_id, self.first)
        self.window.refresh(identity)
        self.window.event_task.result(timeout=5)
        QTest.qWait(20)
        self.assertEqual(self.window.editor.model.rowCount(), len(events))
        self.assertEqual(self.window.tags.text(), "large only")

    def test_native_scheduler_injects_into_own_test_widget(self):
        if self.app.platformName() != "windows":
            self.skipTest("Requires an interactive Windows Qt platform")
        editor = QLineEdit()
        editor.show()
        editor.setFocus()
        editor.activateWindow()
        self.app.processEvents()
        if not editor.hasFocus() or foreground() != int(editor.winId()):
            self.skipTest("The test desktop did not grant keyboard focus")
        self.runtime.start()
        self.window.hook_ready = True
        self.window.configure()
        loop = QEventLoop()
        results = []
        self.runtime.done.connect(lambda result: (results.append(result), loop.quit()))
        self.runtime.play([Event(0, "key_down", 65), Event(20_000_000, "key_up", 65)],
                          PlaybackOptions(lead_ms=50))
        QTimer.singleShot(2000, loop.quit)
        loop.exec()
        self.app.processEvents()
        self.assertTrue(results)
        self.assertEqual(results[0].error, "")
        self.assertEqual(results[0].count, 2)
        self.assertEqual(editor.text().casefold(), "a")
        editor.close()
