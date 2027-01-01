from dataclasses import asdict, replace
import json
import os
from pathlib import Path, PureWindowsPath
from queue import Empty, SimpleQueue
from threading import Lock, Thread
from time import perf_counter, perf_counter_ns
from uuid import uuid4

from .events import Event, LONG_MAX, LONG_MIN, PlaybackOptions
from .hotkeys import MOD_CODES


class Recorder:
    def __init__(self, error):
        self.error = error
        self.lock = Lock()
        self.active = False
        self.keyboard = self.mouse = self.moves = True
        self.raw_mouse = False
        self.exclusions = frozenset()
        self.start_ns = self.count = 0
        self.minimum_ns = self.last_move = 0
        self.thread = self.queue = self.path = None
        self.held = {}
        self.control_keys = set()
        self.used_modifiers = set()
        self.failure = ""
        self.point = None
        self.pending_move = None

    def start(self, directory, settings, coordinates=None):
        with self.lock:
            if self.active or self.thread:
                raise RuntimeError("Recording already active")
            self.keyboard, self.mouse, self.moves = (
                settings[name] for name in ("keyboard", "mouse", "moves")
            )
            self.exclusions = frozenset(
                PureWindowsPath(name.strip()).name.casefold()
                for name in settings["exclusions"].split(";") if name.strip()
            )
            self.minimum_ns = settings["mouse_interval"] * 1_000_000
            options = coordinates.options if coordinates else None
            self.raw_mouse = settings.get("raw_mouse", False) and (self.mouse or self.moves)
            if self.raw_mouse:
                options = options or PlaybackOptions(**settings.get("playback", {}))
                options = replace(options, relative=False, advanced=replace(options.advanced, mode="global"))
            directory.mkdir(parents=True, exist_ok=True)
            self.path = directory / f"{uuid4().hex}.jsonl"
            journal = self.path.open("x", encoding="utf-8")
            self.queue = SimpleQueue()
            if options:
                self.queue.put({"playback": asdict(options)})
            self.failure = ""
            self.point = None
            self.pending_move = None
            self.coordinates = coordinates
            self.held.clear()
            self.used_modifiers.clear()
            self.control_keys.clear()
            self.start_ns = perf_counter_ns()
            self.last_move = -self.minimum_ns
            self.move_kind = None
            self.count = 0
            self.thread = Thread(target=self._write, args=(journal,), name="Recording journal", daemon=True)
            self.thread.start()
            self.active = True

    def _write(self, journal):
        try:
            with journal:
                deadline = perf_counter() + 0.35
                dirty = False
                while True:
                    try:
                        item = self.queue.get(timeout=max(0.0, deadline - perf_counter()))
                    except Empty:
                        item = False
                    if item is None:
                        journal.flush()
                        os.fsync(journal.fileno())
                        return
                    if item is not False:
                        data = item.to_dict() if isinstance(item, Event) else item
                        journal.write(json.dumps(data, separators=(",", ":")) + "\n")
                        dirty = True
                    if perf_counter() >= deadline:
                        if dirty:
                            journal.flush()
                            os.fsync(journal.fileno())
                            dirty = False
                        deadline = perf_counter() + 0.35
        except OSError as exc:
            self.failure = str(exc)
            self.stop_now()
            self.error(self.failure)

    def _append(self, event):
        self.queue.put(event)
        self.count += 1

    def capture(self, now, kind, blocked, **data):
        with self.lock:
            if not self.active:
                return
            t = max(0, now - self.start_ns)
            code = data.get("code", 0)
            key = kind.startswith("key")
            if key and code in self.control_keys:
                if kind == "key_up":
                    self.control_keys.discard(code)
                return
            if blocked:
                self._end_holds(t)
                return
            if not key:
                positioned = kind != "move_relative" and not data.get("at_cursor")
                if self.coordinates:
                    point = self.coordinates(data["x"], data["y"])
                    if point is None:
                        self._end_holds(t)
                        return
                    data["x"], data["y"] = point
                if positioned:
                    self.point = data["x"], data["y"]
                else:
                    del data["x"], data["y"]
            if kind in ("move", "move_relative") and kind != self.move_kind:
                self._flush_move()
                self.move_kind = kind
                self.last_move = t - self.minimum_ns
            if kind == "move_relative":
                self._capture_delta(t, data["dx"], data["dy"])
                return
            self._flush_move()
            identity = ("key" if key else "button", code, data.get("scan", 0), data.get("extended", False))
            if kind == "move":
                if t - self.last_move < self.minimum_ns:
                    return
                self.last_move = t
            if kind in ("key_down", "button_down", "wheel") or (
                kind == "move" and any(event.kind == "button_down" for event in self.held.values())
            ):
                if not key or code not in MOD_CODES:
                    self._use_modifiers()
            if kind.endswith("_up"):
                prior = self.held.pop(identity, None)
                if prior is None:
                    return
                self.used_modifiers.discard(prior)
            event = Event(t, kind, **data)
            if kind.endswith("_down"):
                self.held.setdefault(identity, event)
            self._append(event)

    def _capture_delta(self, timestamp, dx, dy):
        if self.pending_move:
            _, old_x, old_y = self.pending_move
            if LONG_MIN <= old_x + dx <= LONG_MAX and LONG_MIN <= old_y + dy <= LONG_MAX:
                dx, dy = old_x + dx, old_y + dy
            else:
                self._flush_move()
        self.pending_move = timestamp, dx, dy
        if timestamp - self.last_move >= self.minimum_ns:
            self._flush_move()

    def _flush_move(self):
        if self.pending_move is None:
            return
        timestamp, dx, dy = self.pending_move
        self.pending_move = None
        if dx or dy:
            self.last_move = timestamp
            if any(event.kind == "button_down" for event in self.held.values()):
                self._use_modifiers()
            self._append(Event(timestamp, "move_relative", dx=dx, dy=dy))

    def _use_modifiers(self):
        self.used_modifiers.update(
            event for event in self.held.values() if event.kind == "key_down" and event.code in MOD_CODES
        )

    def control(self, now, modifiers):
        with self.lock:
            if not self.active:
                return
            self._flush_move()
            self.control_keys.update(modifiers)
            for identity, event in tuple(self.held.items()):
                if event.kind != "key_down" or event.code not in modifiers:
                    continue
                del self.held[identity]
                if event in self.used_modifiers:
                    self.used_modifiers.discard(event)
                    self._append(replace(event, t_ns=max(0, now - self.start_ns), kind="key_up"))
                else:
                    self.queue.put({"remove": event.to_dict()})
                    self.count -= 1

    def _end_holds(self, timestamp):
        self._flush_move()
        for event in reversed(tuple(self.held.values())):
            kind = "key_up" if event.kind == "key_down" else "button_up"
            release = replace(event, t_ns=timestamp, kind=kind)
            if kind == "button_up":
                if self.raw_mouse:
                    release = replace(release, x=0, y=0, at_cursor=True)
                elif self.point is not None:
                    release = replace(release, x=self.point[0], y=self.point[1])
            self._append(release)
        self.held.clear()
        self.used_modifiers.clear()

    def stop_now(self):
        with self.lock:
            if self.active:
                self.active = False
                self._end_holds(max(0, perf_counter_ns() - self.start_ns))
                self.queue.put(None)

    def finish(self):
        self.stop_now()
        if not self.thread:
            return None, []
        self.thread.join()
        path = self.path
        self.path = self.thread = self.queue = None
        return path, read_journal(path)


def read_journal(path: Path):
    events = []
    removed = set()
    with path.open(encoding="utf-8") as journal:
        for line in journal:
            try:
                data = json.loads(line)
                if "remove" in data:
                    removed.add(Event(**data["remove"]))
                elif "playback" not in data:
                    events.append(Event(**data))
            except (TypeError, ValueError):
                if line.endswith("\n"):
                    raise
    return [event for event in events if event not in removed]


def recorded_options(path):
    with path.open(encoding="utf-8") as journal:
        line = journal.readline()
    if not line.endswith("\n"):
        return None
    metadata = json.loads(line).get("playback")
    return PlaybackOptions(**metadata) if metadata else None
