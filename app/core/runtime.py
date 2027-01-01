from PySide6.QtCore import QObject, Signal

from .player import Player
from .recorder import Recorder
from .tasks import Tasks
from .windows import WindowsDevice, WindowsHooks


class Runtime(QObject):
    command = Signal(str)
    error = Signal(str)
    done = Signal(object)
    task_done = Signal(object, object)
    diagnostic = Signal(float, str, str, str)
    recording_finished = Signal()

    def __init__(self):
        super().__init__()
        self.recorder = Recorder(self.error.emit)
        self.idle_player = Player(WindowsDevice(), self.done.emit)
        self.tasks = Tasks(self._finished, self.diagnostic.emit)
        self.hooks = WindowsHooks(self.recorder, self._dispatch, self.error.emit)

    @property
    def player(self):
        task = self.tasks.last
        return task.player if task else self.idle_player

    def _finished(self, task, result):
        self.done.emit(result)
        self.task_done.emit(task, result)

    def start(self):
        self.hooks.start()

    def start_recording(self, directory, settings, coordinates=None):
        if self.tasks.busy():
            raise RuntimeError("Playback is active")
        if self.recorder.thread:
            raise RuntimeError("Recording already active")
        raw_mouse = settings.get("raw_mouse", False) and settings["moves"]
        self.hooks.set_raw_mouse(raw_mouse)
        try:
            self.recorder.start(directory, settings, coordinates)
        except Exception:
            self.stop_recording()
            raise

    def stop_recording(self):
        self.recorder.stop_now()
        try:
            self.hooks.set_raw_mouse(False)
        except OSError as exc:
            self.error.emit(str(exc))

    def play(self, events, options, macro_id=None, name="Macro"):
        if self.recorder.thread:
            raise RuntimeError("Finish the recording first")
        return self.tasks.start(events, options, macro_id, name)

    def _dispatch(self, action):
        if action in ("stop", "panic"):
            self.tasks.stop_all()
        if action == "pause":
            self.tasks.pause_all()
        if action in ("record", "panic") and self.recorder.active:
            self.recorder.stop_now()
            self.recording_finished.emit()
        elif action not in ("stop", "pause", "panic"):
            self.command.emit(action)

    def shutdown(self):
        self.tasks.shutdown()
        self.stop_recording()
        self.hooks.close()
