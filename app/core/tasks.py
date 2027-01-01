from dataclasses import dataclass, field, replace
from threading import Event, Lock
from time import time
from uuid import uuid4

from .backends import AutomationBackend, BackgroundBackend, GlobalBackend
from .player import Player
from .targets import TargetConflict

BACKENDS = {"uia": AutomationBackend, "background": BackgroundBackend, "global": GlobalBackend}


class SelectedBackend:
    def __init__(self, advanced, stop, claim, log):
        self.advanced, self.stop, self.claim, self.log = advanced, stop, claim, log
        self.backend = None

    def prepare(self, events):
        factory = BACKENDS[self.advanced.effective_mode(events)]
        self.backend = factory(self.advanced, self.stop, self.claim, self.log)
        self.log(f"Backend: {self.backend.name}")
        self.backend.prepare(events)

    def deadline_timer(self):
        from .windows import WindowsDevice

        return WindowsDevice().deadline_timer()

    @property
    def epoch(self):
        return self.backend.epoch if self.backend else 0

    def ensure(self):
        if self.backend:
            self.backend.ensure()

    def send(self, *args, **kwargs):
        return self.backend.send(*args, **kwargs) if self.backend else False

    def cursor(self):
        return self.backend.cursor()

    def finish(self):
        if self.backend:
            self.backend.finish()


@dataclass(slots=True)
class Task:
    id: str
    macro_id: int | None
    name: str
    mode: str
    stop: Event = field(default_factory=Event)
    player: Player | None = None
    backend: SelectedBackend | None = None
    root: int | None = None

    def cancel(self):
        self.stop.set()
        if self.player:
            self.player.stop()


class Tasks:
    def __init__(self, completed, diagnostic):
        self.completed, self.diagnostic = completed, diagnostic
        self.lock = Lock()
        self.active = {}
        self.last = None

    def list(self):
        with self.lock:
            return tuple(self.active.values())

    def busy(self):
        with self.lock:
            return bool(self.active)

    def can_play(self, mode, macro_id):
        with self.lock:
            return not any(task.mode == "global" or mode == "global" or
                           (macro_id is not None and task.macro_id == macro_id) for task in self.active.values())

    def start(self, events, options, macro_id=None, name="Macro"):
        mode = options.advanced.mode
        task = Task(uuid4().hex[:8], macro_id, name, mode)

        def log(message):
            self.diagnostic(time(), task.id, task.name, message)

        def claim(hwnd):
            with self.lock:
                if any(other is not task and other.root == hwnd for other in self.active.values()):
                    raise TargetConflict(f"Another macro already owns target window 0x{hwnd:X}")
                task.root = hwnd

        def finish(result):
            backend = task.backend.backend
            if backend:
                log(f"{backend.name} | events {result.count} | messages/calls {backend.messages} | "
                    f"verified UI values {backend.confirmed} | mean {result.mean_ns / 1e6:.3f} ms | "
                    f"max {result.max_ns / 1e6:.3f} ms")
            if result.error:
                log(result.error)
            log("Stopped" if result.stopped else "Failed" if result.error else "Finished")
            with self.lock:
                self.active.pop(task.id, None)
            self.completed(task, result)

        task.backend = SelectedBackend(options.advanced, task.stop, claim, log)
        task.player = Player(task.backend, finish)
        relative = mode == "global" and (options.advanced.coordinates == "cursor" or
                                         (options.relative and options.advanced.coordinates == "screen"))
        with self.lock:
            if any(other.mode == "global" or mode == "global" or
                   (macro_id is not None and other.macro_id == macro_id) for other in self.active.values()):
                raise TargetConflict("This macro is already running or Global Input is in use")
            self.active[task.id] = task
            self.last = task
            try:
                task.player.start(events, replace(options, relative=relative))
            except Exception:
                self.active.pop(task.id, None)
                raise
        return task

    def stop_all(self):
        for task in self.list():
            task.cancel()

    def pause_all(self):
        for task in self.list():
            task.player.toggle_pause()

    def stop_one(self, task_id):
        with self.lock:
            task = self.active.get(task_id)
        if task:
            task.cancel()

    def shutdown(self):
        tasks = self.list()
        for task in tasks:
            task.cancel()
        for task in tasks:
            task.player.join()
