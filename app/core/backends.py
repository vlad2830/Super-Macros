from abc import ABC, abstractmethod
import ctypes as C
from ctypes import wintypes as W
from time import monotonic, perf_counter_ns

from . import automation
from .events import ACTION_KINDS, KEY_KINDS
from .targets import (
    TargetUnavailable, activate_window, ancestor, child_at, deliver, foreground, geometry, get_class_info,
    managed_focus, minimized, point_call, resolve, restored_geometry, show_window, to_client, to_screen,
)
from .windows import WindowsDevice, api, user

get_layout = api(user, "GetKeyboardLayout", W.HANDLE, W.DWORD)
map_key = api(user, "MapVirtualKeyExW", W.UINT, W.UINT, W.UINT, W.HANDLE)
translate = api(user, "ToUnicodeEx", C.c_int, W.UINT, W.UINT, C.POINTER(C.c_ubyte),
                W.LPWSTR, C.c_int, W.UINT, W.HANDLE)
double_click_ms = api(user, "GetDoubleClickTime", W.UINT)
system_metric = api(user, "GetSystemMetrics", C.c_int, C.c_int)
set_cursor = api(user, "SetCursorPos", W.BOOL, C.c_int, C.c_int)
BUTTON_MESSAGES = {1: (0x201, 0x202, 0x203, 1), 2: (0x204, 0x205, 0x206, 2),
                   3: (0x207, 0x208, 0x209, 16), 4: (0x20B, 0x20C, 0x20D, 32),
                   5: (0x20B, 0x20C, 0x20D, 64)}
MODIFIER_GROUPS = {16: {16, 160, 161}, 17: {17, 162, 163}, 18: {18, 164, 165}}


def packed_point(x, y):
    if not (-32768 <= x <= 32767 and -32768 <= y <= 32767):
        raise ValueError("Windows mouse messages require signed 16-bit coordinates")
    return (x & 0xFFFF) | ((y & 0xFFFF) << 16)


def mapped_client(x, y, recorded, live, mode):
    if mode == "screen":
        return x - live[0], y - live[1]
    if not recorded:
        return x, y
    if mode == "scaled":
        sx, sy = live[2] / recorded[2], live[3] / recorded[3]
    else:
        sx = sy = live[4] / recorded[4]
    return round((x - recorded[0]) * sx), round((y - recorded[1]) * sy)


class InputBackend(ABC):
    name = "Input"
    epoch = 0

    def __init__(self, advanced, stop, claim, log):
        self.options, self.stop, self.claim, self.log = advanced, stop, claim, log
        self.win = WindowsDevice()
        self.target = None
        self.messages = self.confirmed = 0

    def deadline_timer(self):
        return self.win.deadline_timer()

    def prepare(self, events):
        pass

    def ensure(self):
        pass

    def finish(self):
        pass

    def cursor(self):
        return self.win.cursor()

    @abstractmethod
    def send(self, event, position=True):
        raise NotImplementedError


class TargetBackend(InputBackend):
    frame = None

    def prepare(self, events):
        self.connect(wait=self.options.wait_for_window)
        if self.target and self.options.activate and not self.stop.is_set():
            hwnd = self.target.window.hwnd
            if minimized(hwnd):
                show_window(hwnd, 9)
            if not activate_window(hwnd):
                self.log("Windows denied foreground activation")
            else:
                self.log("Target activation requested")

    def connect(self, wait=False):
        for attempt in range(self.options.retries + 1 if wait else 1):
            deadline = monotonic() + (self.options.timeout_ms / 1000 if wait else 0)
            while not self.stop.is_set():
                try:
                    candidate = resolve(self.options.target)
                    if minimized(candidate.window.hwnd) and not self.options.allow_minimized and not self.options.activate:
                        raise TargetUnavailable("Target window is minimized")
                    self.claim(candidate.window.hwnd)
                    self.target = candidate
                    self.epoch += 1
                    if not minimized(candidate.window.hwnd):
                        self.frame = geometry(candidate.window.hwnd)
                    else:
                        self.frame = restored_geometry(candidate.window.hwnd)
                    self.connected()
                    self.log(f"{candidate.window.process} | {candidate.window.title} | PID {candidate.window.pid} | "
                             f"HWND 0x{candidate.hwnd:X} | {candidate.window.state}")
                    return
                except TargetUnavailable:
                    if monotonic() >= deadline:
                        if attempt >= (self.options.retries if wait else 0):
                            raise
                        self.log(f"Target lookup timed out; retry {attempt + 1}")
                        break
                    self.stop.wait(min(0.10, max(0, deadline - monotonic())))
            if self.stop.is_set():
                return

    def connected(self):
        pass

    def ensure(self):
        if self.target and self.target.valid():
            if not self.options.allow_minimized and minimized(self.target.window.hwnd):
                raise TargetUnavailable("Target window was minimized")
            return
        if self.target:
            self.log("Target window lost")
            self.disconnected()
            self.target = None
            self.epoch += 1
            if self.options.reconnect:
                self.connect(wait=True)
            elif self.options.stop_on_close:
                raise TargetUnavailable("Target window closed")
            else:
                self.log("Remaining events will be skipped")
        # A stopped task or a task configured to skip after loss has no destination.

    def disconnected(self):
        pass

    def client_point(self, event):
        root = self.target.window.hwnd
        if not minimized(root):
            self.frame = geometry(root)
        options = self.options
        if options.coordinates == "screen" and not minimized(root):
            return point_call(to_client, root, event.x, event.y)
        return mapped_client(event.x, event.y, options.origin, self.frame, options.coordinates)

    def screen_point(self, client):
        root = self.target.window.hwnd
        if minimized(root):
            return self.frame[0] + client[0], self.frame[1] + client[1]
        return point_call(to_screen, root, *client)


class GlobalBackend(TargetBackend):
    name = "SendInput"

    def prepare(self, events):
        if any(event.kind in ACTION_KINDS and event.kind != "text" for event in events):
            raise ValueError("Use UI Automation for Invoke, Toggle and Select events")
        self.saved_cursor = self.cursor() if self.options.preserve_cursor else None
        if self.options.target:
            super().prepare(events)

    def ensure(self):
        if self.options.target:
            super().ensure()

    def finish(self):
        if getattr(self, "saved_cursor", None) is not None:
            set_cursor(*self.saved_cursor)

    def send(self, event, position=True):
        from dataclasses import replace

        if self.options.target and not self.target:
            return False
        if position and self.target and foreground() != self.target.window.hwnd:
            raise TargetUnavailable("Global Input requires the selected window to be in the foreground")
        if self.target and event.has_position and position and self.options.coordinates in ("client", "scaled"):
            x, y = self.screen_point(self.client_point(event))
            event = replace(event, x=x, y=y)
        self.win.send(event, position=position)
        self.messages += 1
        return True


class BackgroundBackend(TargetBackend):
    def __init__(self, advanced, stop, claim, log):
        super().__init__(advanced, stop, claim, log)
        self.method = "send" if advanced.method == "auto" else advanced.method
        self.name = "PostMessage" if self.method == "post" else "SendMessageTimeout"
        self.keys = {}
        self.buttons = {}
        self.last_down = {}
        self.point = (0, 0)

    def prepare(self, events):
        if any(event.kind == "move_relative" or event.at_cursor for event in events):
            raise ValueError("Relative mouse motion and unpositioned clicks or scrolls require Global Input")
        if any(event.kind in ACTION_KINDS and event.kind != "text" for event in events):
            raise ValueError("Use UI Automation for Invoke, Toggle and Select events")
        if self.options.coordinates == "cursor":
            raise ValueError("Cursor-relative coordinates require Global Input")
        super().prepare(events)

    def disconnected(self):
        self.keys.clear()
        self.buttons.clear()
        self.last_down.clear()

    def packet(self, hwnd, message, wp=0, lp=0):
        if not self.target or not self.target.valid() or ancestor(hwnd, 2) != self.target.window.hwnd:
            raise TargetUnavailable("Destination window closed before delivery")
        deliver(hwnd, message, wp, lp, method=self.method, timeout=min(1000, self.options.timeout_ms))
        self.messages += 1

    def send_text(self, hwnd, value):
        raw = value.encode("utf-16-le", errors="surrogatepass")
        for index in range(0, len(raw), 2):
            if self.stop.is_set():
                return False
            self.packet(hwnd, 0x102, int.from_bytes(raw[index:index + 2], "little"), 1)
        return True

    def send(self, event, position=True):
        if not self.target:
            return False
        if event.kind in KEY_KINDS:
            return self.key(event)
        if event.kind == "text":
            return self.send_text(self.keyboard_target(), event.text)
        self.mouse(event, position)
        return True

    def keyboard_target(self):
        return self.target.hwnd if self.options.target.child else managed_focus(self.target)

    def key(self, event):
        down = event.kind == "key_down"
        if event.code == 231:
            return self.send_text(self.keyboard_target(), chr(event.scan)) if down else False
        layout = get_layout(self.target.thread)
        vk = event.code or map_key(event.scan | (0xE000 if event.extended else 0), 3, layout)
        if not vk:
            raise ValueError("Cannot map keyboard scan code to a virtual key")
        previous = vk in self.keys
        hwnd = self.keys[vk] if previous else self.keyboard_target()
        alt = bool(self.keys.keys() & MODIFIER_GROUPS[18])
        system = alt or vk in MODIFIER_GROUPS[18] or vk == 121
        scan = event.scan or map_key(vk, 0, layout)
        message = (0x104 if down else 0x105) if system else (0x100 if down else 0x101)
        lp = 1 | (scan & 255) << 16 | int(event.extended) << 24 | int(alt) << 29
        lp |= int(previous or not down) << 30 | int(not down) << 31
        if down:
            self.packet(hwnd, message, vk, lp)
            self.keys[vk] = hwnd
            if self.method == "send" and not system and not (self.keys.keys() & MODIFIER_GROUPS[17]):
                state = (C.c_ubyte * 256)()
                for key in self.keys:
                    state[key] = 128
                for generic, group in MODIFIER_GROUPS.items():
                    state[generic] = 128 if self.keys.keys() & group else 0
                buffer = C.create_unicode_buffer(8)
                count = translate(vk, scan, state, buffer, len(buffer), 4, layout)
                if count > 0:
                    self.send_text(hwnd, buffer[:count])
        else:
            self.packet(hwnd, message, vk, lp)
            self.keys.pop(vk, None)
        return True

    def mouse_state(self):
        return (sum(BUTTON_MESSAGES[code][3] for code in self.buttons)
                | (4 if self.keys.keys() & MODIFIER_GROUPS[16] else 0)
                | (8 if self.keys.keys() & MODIFIER_GROUPS[17] else 0))

    def mouse(self, event, position):
        if position:
            self.point = self.client_point(event)
        root = self.target.window.hwnd
        screen = self.screen_point(self.point)
        if event.code in self.buttons and event.kind.startswith("button"):
            hwnd = self.buttons[event.code]
        elif self.buttons and event.kind in ("move", "button_down"):
            hwnd = next(iter(self.buttons.values()))
        else:
            hwnd = self.target.hwnd
            if not self.options.target.child:
                probe = hwnd
                for _ in range(20):
                    local = self.local_point(root, probe, screen)
                    child = child_at(probe, W.POINT(*local), 7)
                    if not child or child == probe:
                        break
                    probe = child
                hwnd = probe
        local = self.local_point(root, hwnd, screen)
        if event.kind == "move":
            self.packet(hwnd, 0x200, self.mouse_state(), packed_point(*local))
        elif event.kind == "wheel":
            for delta, message in ((event.dy, 0x20A), (event.dx, 0x20E)):
                if delta:
                    self.packet(hwnd, message, self.mouse_state() | ((delta & 0xFFFF) << 16), packed_point(*screen))
        else:
            down, up, double, _ = BUTTON_MESSAGES[event.code]
            extra = (event.code - 3) << 16 if event.code >= 4 else 0
            if event.kind == "button_down":
                self.buttons[event.code] = hwnd
                prior = self.last_down.pop(event.code, None)
                now = perf_counter_ns()
                if (prior and prior[0] == hwnd and now - prior[1] <= double_click_ms() * 1_000_000
                        and abs(local[0] - prior[2][0]) <= system_metric(36) // 2
                        and abs(local[1] - prior[2][1]) <= system_metric(37) // 2
                        and get_class_info(hwnd, -26) & 8):
                    down = double
                else:
                    self.last_down[event.code] = hwnd, now, local
                self.packet(hwnd, down, self.mouse_state() | extra, packed_point(*local))
            else:
                state = self.mouse_state() & ~BUTTON_MESSAGES[event.code][3]
                self.packet(hwnd, up, state | extra, packed_point(*local))
                self.buttons.pop(event.code, None)

    def local_point(self, root, hwnd, screen):
        if hwnd == root:
            return self.point
        if minimized(root):
            screen = point_call(to_screen, root, *self.point)
        return point_call(to_client, hwnd, *screen)

    def finish(self):
        if not self.target or not self.target.valid():
            return
        # A down message may have succeeded before a subsequent character packet failed.
        errors = []
        from .events import Event

        for key in tuple(reversed(self.keys)):
            try:
                self.send(Event(0, "key_up", key), False)
            except Exception as exc:
                errors.append(str(exc))
        for code in tuple(reversed(self.buttons)):
            try:
                self.send(Event(0, "button_up", code), False)
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            raise OSError(" | ".join(errors))


class AutomationBackend(TargetBackend):
    name = "UI Automation"
    context = None
    root = selected = client = module = None

    def prepare(self, events):
        if any(event.kind == "move_relative" or event.at_cursor for event in events):
            raise ValueError("Relative mouse motion and unpositioned clicks or scrolls require Global Input")
        actionable = {"invoke", "toggle", "select", "text", "button_up"}
        if not any(event.kind in actionable for event in events):
            raise ValueError("UI Automation requires semantic actions or left clicks")
        if any(event.kind in KEY_KINDS or event.kind == "wheel" or
               (event.kind.startswith("button") and event.code != 1) for event in events):
            raise ValueError("UI Automation cannot replay raw keyboard, wheel or non-left-button events")
        if not self.options.target or not self.options.target.has_element:
            raise ValueError("Select an accessible UI Automation element")
        pointer = None
        for event in events:
            if event.kind == "button_down":
                pointer = event.x, event.y
            elif event.kind in ("move", "button_up") and pointer:
                if abs(event.x - pointer[0]) > system_metric(68) or abs(event.y - pointer[1]) > system_metric(69):
                    raise ValueError("Use Background Input for a pointer drag")
                if event.kind == "button_up":
                    pointer = None
        super().prepare(events)

    def connected(self):
        self.context = automation.automation(min(3000, self.options.timeout_ms))
        try:
            self.client, self.module = self.context.__enter__()
        except Exception:
            self.context = None
            raise
        self.root = self.client.ElementFromHandle(self.target.hwnd)
        self.selected = automation.find_element(self.client, self.root, self.options.target)

    def disconnected(self):
        self.selected = self.root = self.client = self.module = None
        if self.context:
            self.context.__exit__(None, None, None)
            self.context = None

    def finish(self):
        self.disconnected()

    def send(self, event, position=True):
        if not self.selected or event.kind in ("move", "button_down"):
            return False
        action = "invoke" if event.kind == "button_up" else event.kind
        if automation.invoke(self.selected, self.module, action, event.text):
            self.confirmed += 1
        self.messages += 1
        return True
