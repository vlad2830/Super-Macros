from dataclasses import dataclass, replace
from threading import Condition, Thread
from time import perf_counter_ns

from .events import MOUSE_KINDS
from .timing import scaled_offsets, total_ns


@dataclass(frozen=True, slots=True)
class Result:
    count: int
    mean_ns: int
    max_ns: int
    stopped: bool
    error: str = ""


class Player:
    def __init__(self, device, finished):
        self.device = device
        self.finished = finished
        self.condition = Condition()
        self.thread = None
        self.running = False
        self.cancelled = False
        self.paused_at = None
        self.pause_ns = 0
        self.start_ns = 0
        self.duration = None
        self.cycle = 0
        self.timer = None

    def start(self, events, options):
        if not events:
            raise ValueError("Macro has no events")
        with self.condition:
            if self.running:
                raise RuntimeError("Playback is already active")
            self.running, self.cancelled = True, False
            self.paused_at, self.pause_ns = None, 0
            self.start_ns = perf_counter_ns()
            self.duration, self.cycle = None, 0
            self.thread = Thread(target=self._run, args=(events, options), name="Playback", daemon=True)
            self.thread.start()

    def toggle_pause(self):
        with self.condition:
            if self.running and not self.cancelled:
                now = perf_counter_ns()
                if self.paused_at is None:
                    self.paused_at = now
                else:
                    self.pause_ns += now - self.paused_at
                    self.paused_at = None
                self.condition.notify_all()
                if self.timer:
                    self.timer.wake()

    def stop(self):
        with self.condition:
            if self.running:
                self.cancelled = True
                self.condition.notify_all()
                if self.timer:
                    self.timer.wake()

    def join(self):
        if self.thread:
            self.thread.join()

    def snapshot(self):
        with self.condition:
            clock = self.paused_at if self.paused_at is not None else perf_counter_ns()
            elapsed = max(0, clock - self.start_ns - self.pause_ns)
            return self.running, self.paused_at is not None, elapsed, self.duration, self.cycle

    def _wait(self, offset):
        while True:
            timer = None
            ensure = getattr(self.device, "ensure", None)
            if ensure:
                epoch = self.device.epoch
                before = perf_counter_ns()
                ensure()
                if self.device.epoch != epoch:
                    after = perf_counter_ns()
                    with self.condition:
                        if self.paused_at is None:
                            self.start_ns += after - before
            with self.condition:
                if self.cancelled:
                    return None
                if self.paused_at is not None:
                    self.condition.wait(0.20 if ensure else None)
                    continue
                remaining = self.start_ns + self.pause_ns + offset - perf_counter_ns()
                if remaining <= 0:
                    return -remaining
                if remaining > 350_000:
                    if ensure:
                        remaining = min(remaining, 200_000_000)
                    if self.timer:
                        timer = self.timer
                        timer.clear()
                    else:
                        self.condition.wait((remaining - 250_000) / 1_000_000_000)
            if timer:
                timer.wait_ns(remaining - 150_000)

    def _release(self, held):
        errors = []
        for identity in reversed(tuple(held)):
            event = held[identity]
            kind = "key_up" if event.kind == "key_down" else "button_up"
            try:
                self.device.send(replace(event, kind=kind), position=False)
                del held[identity]
            except Exception as exc:
                errors.append(str(exc))
        return errors

    def _run(self, events, options):
        held = {}
        count = delay_sum = worst = 0
        error = ""
        try:
            create_timer = getattr(self.device, "deadline_timer", None)
            if create_timer:
                with self.condition:
                    self.timer = create_timer()
            if callable(events):
                events = events()
            if not events:
                raise ValueError("Macro has no events")
            prepare = getattr(self.device, "prepare", None)
            if prepare:
                prepare(events)
            if self.cancelled:
                return
            epoch = getattr(self.device, "epoch", 0)
            offsets = scaled_offsets(events, options.speed)
            duration = offsets[-1]
            with self.condition:
                self.start_ns = self.paused_at if self.paused_at is not None else perf_counter_ns()
                self.pause_ns = 0
                self.duration = total_ns(duration, options)
            first_mouse = next((event for event in events if event.kind in MOUSE_KINDS), None)
            lead = options.lead_ms * 1_000_000
            gap = options.gap_ms * 1_000_000
            period = duration + gap
            if not options.repeats and not period:
                period = 1_000_000
            number = 0
            while not options.repeats or number < options.repeats:
                base = lead + period * number
                if self._wait(base) is None:
                    break
                with self.condition:
                    self.cycle = number + 1
                offset_x = offset_y = 0
                if options.relative and first_mouse:
                    x, y = self.device.cursor()
                    offset_x, offset_y = x - first_mouse.x, y - first_mouse.y
                for event, offset in zip(events, offsets):
                    if event.kind in MOUSE_KINDS and (offset_x or offset_y):
                        event = replace(
                            event, x=min(2**31 - 1, max(-(2**31), event.x + offset_x)),
                            y=min(2**31 - 1, max(-(2**31), event.y + offset_y)),
                        )
                    while True:
                        late = self._wait(base + offset)
                        if late is None:
                            break
                        with self.condition:
                            if self.cancelled or self.paused_at is not None:
                                continue
                            late = max(0, perf_counter_ns() - self.start_ns - self.pause_ns - base - offset)
                        # SendInput can synchronously hand control to an input hook.
                        delivered = self.device.send(event)
                        break
                    if late is None:
                        return
                    updated_epoch = getattr(self.device, "epoch", 0)
                    if updated_epoch != epoch:
                        epoch = updated_epoch
                        held.clear()
                    if delivered is False:
                        continue
                    count += 1
                    delay_sum += late
                    worst = max(worst, late)
                    identity = (event.kind.split("_")[0], event.code, event.scan, event.extended)
                    if event.kind.endswith("_down"):
                        held[identity] = event
                    elif event.kind.endswith("_up"):
                        held.pop(identity, None)
                errors = self._release(held)
                if errors:
                    raise OSError("; ".join(errors))
                number += 1
        except Exception as exc:
            error = str(exc)
        finally:
            release_errors = self._release(held)
            finish = getattr(self.device, "finish", None)
            if finish:
                try:
                    finish()
                except Exception as exc:
                    release_errors.append(str(exc))
            if release_errors:
                error = " | ".join(filter(None, (error, *release_errors)))
            with self.condition:
                stopped = self.cancelled
                self.running = False
                if self.timer:
                    self.timer.close()
                    self.timer = None
            self.finished(Result(count, delay_sum // max(1, count), worst, stopped, error))
