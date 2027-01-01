import ctypes as C
from ctypes import wintypes as W
from pathlib import PureWindowsPath
import os
from queue import SimpleQueue
from threading import Event as ThreadEvent, Thread
from time import perf_counter_ns

from .events import KEY_KINDS
from .hotkeys import MOD_CODES

user = C.WinDLL("user32", use_last_error=True)
kernel = C.WinDLL("kernel32", use_last_error=True)
ULONG_PTR = C.c_size_t
LRESULT = C.c_ssize_t
HOOK = C.WINFUNCTYPE(LRESULT, C.c_int, W.WPARAM, W.LPARAM)
OWN_PID = os.getpid()


def api(dll, name, result, *arguments):
    fn = getattr(dll, name)
    fn.restype = result
    fn.argtypes = arguments
    return fn


class KBD(C.Structure):
    _fields_ = [("vk", W.DWORD), ("scan", W.DWORD), ("flags", W.DWORD),
                ("time", W.DWORD), ("extra", ULONG_PTR)]


class MOUSE(C.Structure):
    _fields_ = [("point", W.POINT), ("data", W.DWORD), ("flags", W.DWORD),
                ("time", W.DWORD), ("extra", ULONG_PTR)]


class CursorInfo(C.Structure):
    _fields_ = [("size", W.DWORD), ("flags", W.DWORD), ("handle", W.HANDLE), ("point", W.POINT)]

    @property
    def visible(self):
        return bool(self.flags & 1 and self.handle)  # CURSOR_SHOWING


class RawInputDevice(C.Structure):
    _fields_ = [("page", W.USHORT), ("usage", W.USHORT), ("flags", W.DWORD), ("window", W.HWND)]


class RawInputHeader(C.Structure):
    _fields_ = [("type", W.DWORD), ("size", W.DWORD), ("device", W.HANDLE), ("param", W.WPARAM)]


class RawMouse(C.Structure):
    _fields_ = [("flags", W.USHORT), ("buttons", W.ULONG), ("raw_buttons", W.ULONG), ("dx", W.LONG),
                ("dy", W.LONG), ("extra", W.ULONG)]


class RawMouseInput(C.Structure):
    _fields_ = [("header", RawInputHeader), ("mouse", RawMouse)]


class MouseInput(C.Structure):
    _fields_ = [("x", W.LONG), ("y", W.LONG), ("data", W.DWORD), ("flags", W.DWORD),
                ("time", W.DWORD), ("extra", ULONG_PTR)]


class KeyboardInput(C.Structure):
    _fields_ = [("vk", W.WORD), ("scan", W.WORD), ("flags", W.DWORD),
                ("time", W.DWORD), ("extra", ULONG_PTR)]


class Payload(C.Union):
    _fields_ = [("mouse", MouseInput), ("keyboard", KeyboardInput)]


class Input(C.Structure):
    _fields_ = [("type", W.DWORD), ("payload", Payload)]


install_hook = api(user, "SetWindowsHookExW", W.HHOOK, C.c_int, HOOK, W.HINSTANCE, W.DWORD)
unhook = api(user, "UnhookWindowsHookEx", W.BOOL, W.HHOOK)
next_hook = api(user, "CallNextHookEx", LRESULT, W.HHOOK, C.c_int, W.WPARAM, W.LPARAM)
get_message = api(user, "GetMessageW", W.BOOL, C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT)
peek_message = api(user, "PeekMessageW", W.BOOL, C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT, W.UINT)
dispatch_message = api(user, "DispatchMessageW", LRESULT, C.POINTER(W.MSG))
default_window = api(user, "DefWindowProcW", LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
create_window = api(user, "CreateWindowExW", W.HWND, W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
                    C.c_int, C.c_int, C.c_int, C.c_int, W.HWND, W.HMENU, W.HINSTANCE, C.c_void_p)
destroy_window = api(user, "DestroyWindow", W.BOOL, W.HWND)
register_raw = api(user, "RegisterRawInputDevices", W.BOOL, C.POINTER(RawInputDevice), W.UINT, W.UINT)
get_raw = api(user, "GetRawInputData", W.UINT, W.HANDLE, W.UINT, C.c_void_p, C.POINTER(W.UINT), W.UINT)
post_thread = api(user, "PostThreadMessageW", W.BOOL, W.DWORD, W.UINT, W.WPARAM, W.LPARAM)
register = api(user, "RegisterHotKey", W.BOOL, W.HWND, C.c_int, W.UINT, W.UINT)
unregister = api(user, "UnregisterHotKey", W.BOOL, W.HWND, C.c_int)
foreground = api(user, "GetForegroundWindow", W.HWND)
window_at = api(user, "WindowFromPoint", W.HWND, W.POINT)
window_pid = api(user, "GetWindowThreadProcessId", W.DWORD, W.HWND, C.POINTER(W.DWORD))
open_process = api(kernel, "OpenProcess", W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
close_handle = api(kernel, "CloseHandle", W.BOOL, W.HANDLE)
process_path = api(kernel, "QueryFullProcessImageNameW", W.BOOL,
                   W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD))
module_handle = api(kernel, "GetModuleHandleW", W.HMODULE, W.LPCWSTR)
thread_id = api(kernel, "GetCurrentThreadId", W.DWORD)
send_input = api(user, "SendInput", W.UINT, W.UINT, C.POINTER(Input), C.c_int)
metric = api(user, "GetSystemMetrics", C.c_int, C.c_int)
get_cursor = api(user, "GetCursorPos", W.BOOL, C.POINTER(W.POINT))
get_cursor_info = api(user, "GetCursorInfo", W.BOOL, C.POINTER(CursorInfo))
dpi_context = api(user, "SetProcessDpiAwarenessContext", W.BOOL, W.HANDLE)
thread_dpi = api(user, "SetThreadDpiAwarenessContext", W.HANDLE, W.HANDLE)
create_timer = api(kernel, "CreateWaitableTimerExW", W.HANDLE, C.c_void_p, W.LPCWSTR, W.DWORD, W.DWORD)
create_event = api(kernel, "CreateEventW", W.HANDLE, C.c_void_p, W.BOOL, W.BOOL, W.LPCWSTR)
set_timer = api(kernel, "SetWaitableTimer", W.BOOL, W.HANDLE, C.POINTER(C.c_longlong),
                W.LONG, C.c_void_p, C.c_void_p, W.BOOL)
set_event = api(kernel, "SetEvent", W.BOOL, W.HANDLE)
reset_event = api(kernel, "ResetEvent", W.BOOL, W.HANDLE)
wait_handles = api(kernel, "WaitForMultipleObjects", W.DWORD, W.DWORD, C.POINTER(W.HANDLE), W.BOOL, W.DWORD)

MOUSE_BUTTON_MESSAGES = {
    0x201: ("button_down", 1), 0x202: ("button_up", 1),
    0x204: ("button_down", 2), 0x205: ("button_up", 2),
    0x207: ("button_down", 3), 0x208: ("button_up", 3),
}
MOUSE_FLAGS = {1: (2, 4), 2: (8, 16), 3: (32, 64), 4: (128, 256), 5: (128, 256)}
MOD_FLAGS = {"Alt": 1, "Ctrl": 2, "Shift": 4, "Win": 8}
KEY_COMMAND = 0x8001
WM_INPUT = 0x00FF
RID_INPUT = 0x10000003
RIDEV_INPUTSINK = 0x0100
RIDEV_REMOVE = 0x0001
MOUSE_MOVE_ABSOLUTE = 0x0001


def enable_dpi():
    dpi_context(W.HANDLE(-4))


def mouse_packet(flags, data=0, x=0, y=0):
    return Input(0, Payload(mouse=MouseInput(x, y, data & 0xFFFFFFFF, flags, 0, 0)))


def cursor_info():
    info = CursorInfo(size=C.sizeof(CursorInfo))
    return info if get_cursor_info(C.byref(info)) else None


class DeadlineTimer:
    def __init__(self):
        self.timer = create_timer(None, None, 2, 0x1F0003)
        self.signal = create_event(None, True, False, None) if self.timer else None
        self.handles = (W.HANDLE * 2)(self.signal, self.timer)

    def wake(self):
        set_event(self.signal)

    def clear(self):
        reset_event(self.signal)

    def wait_ns(self, remaining):
        delay = C.c_longlong(-max(1, remaining // 100))
        if not set_timer(self.timer, C.byref(delay), 0, None, None, False):
            raise C.WinError(C.get_last_error())
        if wait_handles(2, self.handles, False, 0xFFFFFFFF) == 0xFFFFFFFF:
            raise C.WinError(C.get_last_error())

    def close(self):
        for handle in self.handles:
            if handle:
                close_handle(handle)


class WindowsDevice:
    def deadline_timer(self):
        thread_dpi(W.HANDLE(-4))
        timer = DeadlineTimer()
        if timer.timer and timer.signal:
            return timer
        timer.close()
        return None

    def cursor(self):
        point = W.POINT()
        if not get_cursor(C.byref(point)):
            raise C.WinError(C.get_last_error())
        return point.x, point.y

    def send(self, event, position=True):
        packets = []
        if event.kind == "text":
            raw = event.text.encode("utf-16-le", errors="surrogatepass")
            for index in range(0, len(raw), 2):
                unit = int.from_bytes(raw[index:index + 2], "little")
                for flags in (4, 6):
                    packets.append(Input(1, Payload(keyboard=KeyboardInput(0, unit, flags, 0, 0))))
        elif event.kind in KEY_KINDS:
            vk, scan = event.code, event.scan
            flags = (2 if event.kind == "key_up" else 0) | (1 if event.extended else 0)
            if vk == 231:
                vk, flags = 0, flags | 4
            elif scan and vk not in (19, 44):
                vk, flags = 0, flags | 8
            packets.append(Input(1, Payload(keyboard=KeyboardInput(vk, scan, flags, 0, 0))))
        elif event.kind == "move_relative":
            packets.append(mouse_packet(0x2001, x=event.dx, y=event.dy))  # MOVE | MOVE_NOCOALESCE
        else:
            if position and event.has_position:
                left, top, width, height = (metric(index) for index in (76, 77, 78, 79))
                # Windows absolute coordinates refer to the full virtual desktop.
                x = min(max(event.x - left, 0), max(0, width - 1))
                y = min(max(event.y - top, 0), max(0, height - 1))
                # Use the first normalized value that maps to the requested pixel.
                nx = min(65535, (x * 65536 + max(1, width) - 1) // max(1, width))
                ny = min(65535, (y * 65536 + max(1, height) - 1) // max(1, height))
                packets.append(mouse_packet(0xE001, x=nx, y=ny))
            if event.kind.startswith("button"):
                flags = MOUSE_FLAGS[event.code][event.kind == "button_up"]
                packets.append(mouse_packet(flags, max(0, event.code - 3)))
            elif event.kind == "wheel":
                if event.dy:
                    packets.append(mouse_packet(0x0800, event.dy))
                if event.dx:
                    packets.append(mouse_packet(0x1000, event.dx))
        if packets:
            array = (Input * len(packets))(*packets)
            C.set_last_error(0)
            if send_input(len(packets), array, C.sizeof(Input)) != len(packets):
                raise OSError(C.get_last_error(), "Windows rejected SendInput (check desktop and application permissions)")


class WindowsHooks:
    def __init__(self, recorder, action, error):
        self.recorder, self.action, self.error = recorder, action, error
        self.ready = ThreadEvent()
        self.pending = SimpleQueue()
        self.ident = None
        self.raw_window = None
        self.raw_enabled = False
        self.failure = None
        self.keys = {}
        self.registered = {}
        self.reverse_ids = {}
        self.next_id = 1
        self.held = set()
        self.eaten = set()
        self.processes = {}
        self.suspended = False

    def start(self):
        self.thread = Thread(target=self._loop, name="Win32 input", daemon=True)
        self.thread.start()
        if not self.ready.wait(5):
            raise OSError("Timed out installing Windows input hooks")
        if self.failure:
            raise OSError(self.failure)

    def close(self):
        if self.ident:
            post_thread(self.ident, 0x0012, 0, 0)
        if hasattr(self, "thread"):
            self.thread.join(3)

    def configure(self, keys, suspended=False):
        if not self.ident:
            raise OSError("Windows input hooks are unavailable")
        completed, errors = ThreadEvent(), []
        self.pending.put((keys, suspended, completed, errors))
        if not post_thread(self.ident, KEY_COMMAND, 0, 0) or not completed.wait(3):
            raise OSError("Could not update Windows hotkeys")
        if errors:
            raise ValueError(errors[0])

    def set_raw_mouse(self, enabled):
        if enabled == self.raw_enabled:
            return
        if enabled and not self.raw_window:
            raise OSError("Windows Raw Input window is unavailable")
        device = RawInputDevice(1, 2, RIDEV_INPUTSINK if enabled else RIDEV_REMOVE,
                                self.raw_window if enabled else None)
        if not register_raw(C.byref(device), 1, C.sizeof(device)):
            raise C.WinError(C.get_last_error())
        self.raw_enabled = enabled

    def _configure(self, keys, suspended):
        desired = set() if suspended else {key for key in keys if key[1] != 123}
        added = {}
        try:
            for chord in sorted(desired - self.registered.keys(), key=str):
                mods, vk = chord
                ident = self.next_id
                self.next_id = 1 if ident >= 0xBFFF else ident + 1
                if not register(None, ident, 0x4000 | sum(MOD_FLAGS[mod] for mod in mods), vk):
                    label = "+".join((*sorted(mods), str(vk)))
                    raise ValueError(f"Windows hotkey unavailable: {label} ({keys[chord]})")
                added[chord] = ident
        except ValueError:
            for ident in added.values():
                unregister(None, ident)
            raise
        for chord in self.registered.keys() - desired:
            unregister(None, self.registered.pop(chord))
        self.registered.update(added)
        self.reverse_ids = {ident: chord for chord, ident in self.registered.items()}
        self.keys = keys
        self.suspended = suspended

    def _loop(self):
        thread_dpi(W.HANDLE(-4))
        keyboard = mouse = None
        kb_fn, mouse_fn = HOOK(self._keyboard), HOOK(self._mouse)
        msg = W.MSG()
        try:
            peek_message(C.byref(msg), None, 0, 0, 0)
            keyboard = install_hook(13, kb_fn, module_handle(None), 0)
            mouse = install_hook(14, mouse_fn, module_handle(None), 0)
            if not keyboard or not mouse:
                raise C.WinError(C.get_last_error())
            self.raw_window = create_window(0, "Static", None, 0, 0, 0, 0, 0,
                                            W.HWND(-3), None, module_handle(None), None)
            self.ident = thread_id()
            self.ready.set()
            while get_message(C.byref(msg), None, 0, 0) > 0:
                if msg.message == KEY_COMMAND:
                    keys, suspended, completed, errors = self.pending.get()
                    try:
                        self._configure(keys, suspended)
                    except (ValueError, OSError) as exc:
                        errors.append(str(exc))
                    finally:
                        completed.set()
                elif self.raw_window and msg.hWnd == self.raw_window and msg.message == WM_INPUT:
                    try:
                        if self.raw_enabled and self.recorder.active:
                            self._raw_mouse(msg.lParam)
                    except Exception as exc:
                        self.error(str(exc))
                    finally:
                        default_window(msg.hWnd, msg.message, msg.wParam, msg.lParam)
                elif msg.hWnd:
                    dispatch_message(C.byref(msg))
        except Exception as exc:
            self.failure = str(exc)
            self.error(self.failure)
        finally:
            if self.raw_window:
                try:
                    self.set_raw_mouse(False)
                except OSError as exc:
                    self.error(str(exc))
                finally:
                    destroy_window(self.raw_window)
                    self.raw_window = None
            for ident in self.registered.values():
                unregister(None, ident)
            if keyboard:
                unhook(keyboard)
            if mouse:
                unhook(mouse)
            self.ident = None
            self.ready.set()

    def _excluded(self, hwnd, now):
        if not hwnd:
            return False
        pid = W.DWORD()
        window_pid(hwnd, C.byref(pid))
        if pid.value == OWN_PID:
            return True
        excluded = self.recorder.exclusions
        if not excluded or not pid.value:
            return False
        if len(self.processes) > 128:
            self.processes.clear()
        entry = self.processes.get(pid.value)
        if not entry or now - entry[0] > 3_000_000_000:
            name = ""
            handle = open_process(0x1000, False, pid.value)
            if handle:
                try:
                    path = C.create_unicode_buffer(32768)
                    length = W.DWORD(len(path))
                    if process_path(handle, 0, path, C.byref(length)):
                        name = PureWindowsPath(path.value).name.casefold()
                finally:
                    close_handle(handle)
            entry = now, name
            self.processes[pid.value] = entry
        return entry[1] in excluded

    def _keyboard(self, code, message, data):
        if code >= 0:
            try:
                raw = C.cast(data, C.POINTER(KBD)).contents
                if not raw.flags & 0x10:
                    now = perf_counter_ns()
                    vk, down = raw.vk, message in (0x100, 0x104)
                    if down:
                        first = vk not in self.held
                        self.held.add(vk)
                        if vk in self.eaten:
                            return 1
                        modifiers = frozenset(MOD_CODES[key] for key in self.held if key in MOD_CODES)
                        action = self.keys.get((modifiers, vk))
                        if first and action and (not self.suspended or action == "panic"):
                            self.eaten.add(vk)
                            self.recorder.control(now, self.held.intersection(MOD_CODES))
                            self.action(action)
                            return 1
                    else:
                        self.held.discard(vk)
                        if vk in self.eaten:
                            self.eaten.discard(vk)
                            return 1
                    if self.recorder.active and self.recorder.keyboard and (vk or raw.scan):
                        blocked = self._excluded(foreground(), now)
                        self.recorder.capture(now, "key_down" if down else "key_up", blocked,
                                              code=vk, scan=raw.scan, extended=bool(raw.flags & 1))
            except Exception as exc:
                self.error(str(exc))
        return next_hook(None, code, message, data)

    def _mouse(self, code, message, data):
        moving = message == 0x200
        enabled = self.recorder.moves if moving else self.recorder.mouse
        if code >= 0 and self.recorder.active and enabled:
            try:
                raw = C.cast(data, C.POINTER(MOUSE)).contents
                if not raw.flags & 1:
                    game_mode = self.recorder.raw_mouse
                    info = cursor_info() if game_mode else None
                    relative = game_mode and (info is None or not info.visible)
                    if moving and relative:
                        return next_hook(None, code, message, data)
                    now = perf_counter_ns()
                    blocked = self._excluded(foreground(), now) or self._excluded(window_at(raw.point), now)
                    kwargs = {"x": raw.point.x, "y": raw.point.y}
                    if relative:
                        kwargs["at_cursor"] = True
                    if moving:
                        kind = "move"
                    elif message in MOUSE_BUTTON_MESSAGES:
                        kind, kwargs["code"] = MOUSE_BUTTON_MESSAGES[message]
                    elif message in (0x20B, 0x20C):
                        kind = "button_down" if message == 0x20B else "button_up"
                        kwargs["code"] = 3 + (raw.data >> 16)
                    elif message in (0x20A, 0x20E):
                        kind = "wheel"
                        kwargs["dy" if message == 0x20A else "dx"] = C.c_short(raw.data >> 16).value
                    else:
                        return next_hook(None, code, message, data)
                    self.recorder.capture(now, kind, blocked, **kwargs)
            except Exception as exc:
                self.error(str(exc))
        return next_hook(None, code, message, data)

    def _raw_mouse(self, handle):
        if not self.recorder.moves:
            return
        packet = RawMouseInput()
        size = W.UINT(C.sizeof(packet))
        if get_raw(handle, RID_INPUT, C.byref(packet), C.byref(size), C.sizeof(RawInputHeader)) != C.sizeof(packet):
            return
        # Mouse input injected with SendInput has no device handle.
        if packet.header.type != 0 or not packet.header.device:
            return
        raw = packet.mouse
        if raw.flags & MOUSE_MOVE_ABSOLUTE or not (raw.dx or raw.dy):
            return
        info = cursor_info()
        if info is not None:
            if info.visible:
                return
            point = info.point
        else:
            point = W.POINT()
            if not get_cursor(C.byref(point)):
                return
        now = perf_counter_ns()
        blocked = self._excluded(foreground(), now) or self._excluded(window_at(point), now)
        self.recorder.capture(now, "move_relative", blocked, dx=raw.dx, dy=raw.dy, x=point.x, y=point.y)
