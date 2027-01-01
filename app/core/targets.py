import ctypes as C
from ctypes import wintypes as W
from dataclasses import dataclass, replace
from functools import lru_cache
import ntpath
from time import monotonic

from .advanced import TargetSpec
from .windows import (
    OWN_PID, ULONG_PTR, api, close_handle, foreground, open_process, process_path, user, window_at, window_pid,
)

ENUM = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
enum_windows = api(user, "EnumWindows", W.BOOL, ENUM, W.LPARAM)
enum_children = api(user, "EnumChildWindows", W.BOOL, W.HWND, ENUM, W.LPARAM)
visible = api(user, "IsWindowVisible", W.BOOL, W.HWND)
is_window = api(user, "IsWindow", W.BOOL, W.HWND)
minimized = api(user, "IsIconic", W.BOOL, W.HWND)
get_text = api(user, "GetWindowTextW", C.c_int, W.HWND, W.LPWSTR, C.c_int)
class_name = api(user, "GetClassNameW", C.c_int, W.HWND, W.LPWSTR, C.c_int)
control_id = api(user, "GetDlgCtrlID", C.c_int, W.HWND)
ancestor = api(user, "GetAncestor", W.HWND, W.HWND, W.UINT)
parent = api(user, "GetParent", W.HWND, W.HWND)
client_rect = api(user, "GetClientRect", W.BOOL, W.HWND, C.POINTER(W.RECT))
to_screen = api(user, "ClientToScreen", W.BOOL, W.HWND, C.POINTER(W.POINT))
to_client = api(user, "ScreenToClient", W.BOOL, W.HWND, C.POINTER(W.POINT))
get_dpi = api(user, "GetDpiForWindow", W.UINT, W.HWND)
activate_window = api(user, "SetForegroundWindow", W.BOOL, W.HWND)
show_window = api(user, "ShowWindowAsync", W.BOOL, W.HWND, C.c_int)
child_at = api(user, "ChildWindowFromPointEx", W.HWND, W.HWND, W.POINT, W.UINT)
send_timeout = api(user, "SendMessageTimeoutW", C.c_ssize_t, W.HWND, W.UINT, W.WPARAM,
                   W.LPARAM, W.UINT, W.UINT, C.POINTER(ULONG_PTR))
post_message = api(user, "PostMessageW", W.BOOL, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
get_class_info = api(user, "GetClassLongW", W.DWORD, W.HWND, C.c_int)
window_style = api(user, "GetWindowLongW", W.LONG, W.HWND, C.c_int)
has_menu = api(user, "GetMenu", W.HMENU, W.HWND)
adjust_rect = api(user, "AdjustWindowRectExForDpi", W.BOOL, C.POINTER(W.RECT),
                  W.DWORD, W.BOOL, W.DWORD, W.UINT)


class Placement(C.Structure):
    _fields_ = [("size", W.UINT), ("flags", W.UINT), ("command", W.UINT), ("minimum", W.POINT),
                ("maximum", W.POINT), ("normal", W.RECT)]


class Monitor(C.Structure):
    _fields_ = [("size", W.DWORD), ("monitor", W.RECT), ("work", W.RECT), ("flags", W.DWORD)]


get_placement = api(user, "GetWindowPlacement", W.BOOL, W.HWND, C.POINTER(Placement))
nearest_monitor = api(user, "MonitorFromWindow", W.HANDLE, W.HWND, W.DWORD)
monitor_info = api(user, "GetMonitorInfoW", W.BOOL, W.HANDLE, C.POINTER(Monitor))


class GUIInfo(C.Structure):
    _fields_ = [("size", W.DWORD), ("flags", W.DWORD), ("active", W.HWND), ("focus", W.HWND),
                ("capture", W.HWND), ("menu", W.HWND), ("move", W.HWND), ("caret", W.HWND), ("rect", W.RECT)]


gui_info = api(user, "GetGUIThreadInfo", W.BOOL, W.DWORD, C.POINTER(GUIInfo))


class TargetUnavailable(RuntimeError):
    pass


class TargetConflict(RuntimeError):
    pass


def enumerate_handles(root=None):
    handles = []

    @ENUM
    def collect(hwnd, _):
        handles.append(int(hwnd))
        return True

    if root is None:
        enum_windows(collect, 0)
    else:
        enum_children(root, collect, 0)
    return handles


def owner(hwnd):
    pid = W.DWORD()
    thread = window_pid(hwnd, C.byref(pid))
    return thread, pid.value


@lru_cache(maxsize=256)
def executable_path(pid, cache_bucket):
    handle = open_process(0x1000, False, pid)
    if not handle:
        return ""
    try:
        path = C.create_unicode_buffer(32768)
        size = W.DWORD(len(path))
        return path.value if process_path(handle, 0, path, C.byref(size)) else ""
    finally:
        close_handle(handle)


def read_string(fn, hwnd, limit):
    value = C.create_unicode_buffer(limit)
    fn(hwnd, value, limit)
    return value.value


@dataclass(frozen=True, slots=True)
class Window:
    hwnd: int
    pid: int
    executable: str
    title: str
    class_name: str
    state: str

    @property
    def process(self):
        return ntpath.basename(self.executable) or f"PID {self.pid}"

    def spec(self, *, match_title=True, process=False):
        if process:
            return TargetSpec(self.executable)
        return TargetSpec(self.executable, self.class_name, self.title if match_title else "")


def window_details(hwnd):
    _, pid = owner(hwnd)
    title = read_string(get_text, hwnd, 1024)
    name = read_string(class_name, hwnd, 256)
    state = "minimized" if minimized(hwnd) else "active" if foreground() == hwnd else "inactive"
    return Window(hwnd, pid, executable_path(pid, int(monotonic() // 3)), title, name, state)


def windows():
    rows = []
    for hwnd in enumerate_handles():
        if visible(hwnd):
            row = window_details(hwnd)
            if row.pid != OWN_PID and row.title:
                rows.append(row)
    return rows


def child_signature(root, hwnd):
    chain = []
    current = hwnd
    while current != root:
        if not current:
            raise TargetUnavailable("The child window no longer belongs to the target")
        container = parent(current)
        if not container:
            raise TargetUnavailable("The child window no longer belongs to the target")
        name, number = read_string(class_name, current, 256), control_id(current)
        peers = [item for item in enumerate_handles(container)
                 if parent(item) == container and parent_class_id(item) == (name, number)]
        try:
            chain.append((name, number, peers.index(current)))
        except ValueError as exc:
            raise TargetUnavailable("The child window closed") from exc
        current = container
    return tuple(reversed(chain))


def parent_class_id(hwnd):
    return read_string(class_name, hwnd, 256), control_id(hwnd)


def match_windows(spec, candidates):
    target_exe = ntpath.normcase(ntpath.normpath(spec.executable))
    path_expected = bool(ntpath.dirname(spec.executable))
    matches = [
        row for row in candidates if row.executable
        and (ntpath.normcase(ntpath.normpath(row.executable)) if path_expected else
             ntpath.normcase(ntpath.basename(row.executable))) == target_exe
        and (not spec.window_class or row.class_name == spec.window_class)
        and (not spec.title or row.title == spec.title)
    ]
    if len(matches) > 1:
        raise TargetConflict("Several windows match the target. Select a specific window/title.")
    if not matches:
        raise TargetUnavailable("Target window was not found")
    return matches[0]


@dataclass(frozen=True, slots=True)
class ResolvedTarget:
    window: Window
    hwnd: int
    thread: int
    pid: int

    def valid(self):
        return (bool(is_window(self.hwnd)) and owner(self.hwnd) == (self.thread, self.pid)
                and ancestor(self.hwnd, 2) == self.window.hwnd
                and owner(self.window.hwnd)[1] == self.window.pid)


def resolve(spec):
    if spec is None:
        raise TargetUnavailable("Select a target application before playback")
    root = match_windows(spec, windows())
    hwnd = root.hwnd
    for name, number, index in spec.child:
        peers = [item for item in enumerate_handles(hwnd)
                 if parent(item) == hwnd and parent_class_id(item) == (name, number)]
        if index < 0 or index >= len(peers):
            raise TargetUnavailable("Target child window was not found")
        hwnd = peers[index]
    thread, pid = owner(hwnd)
    target = ResolvedTarget(root, hwnd, thread, pid)
    if not target.valid():
        raise TargetUnavailable("The target window changed while being resolved")
    return target


def point_call(function, hwnd, x, y):
    p = W.POINT(x, y)
    if not function(hwnd, C.byref(p)):
        raise TargetUnavailable("Could not map target window coordinates")
    return p.x, p.y


def geometry(hwnd):
    rect = W.RECT()
    if not client_rect(hwnd, C.byref(rect)):
        raise TargetUnavailable("Could not read the target client rectangle")
    x, y = point_call(to_screen, hwnd, 0, 0)
    return x, y, max(1, rect.right), max(1, rect.bottom), get_dpi(hwnd) or 96


def restored_geometry(hwnd):
    placement = Placement(size=C.sizeof(Placement))
    if not get_placement(hwnd, C.byref(placement)):
        return geometry(hwnd)
    normal = placement.normal
    extended = window_style(hwnd, -20)
    dpi = get_dpi(hwnd) or 96
    border = W.RECT()
    adjust_rect(C.byref(border), window_style(hwnd, -16), bool(has_menu(hwnd)), extended, dpi)
    x, y = normal.left - border.left, normal.top - border.top
    if not extended & 0x80:
        monitor = Monitor(size=C.sizeof(Monitor))
        if monitor_info(nearest_monitor(hwnd, 2), C.byref(monitor)):
            x += monitor.work.left - monitor.monitor.left
            y += monitor.work.top - monitor.monitor.top
    return (x, y, max(1, normal.right - normal.left - border.right + border.left),
            max(1, normal.bottom - normal.top - border.bottom + border.top), dpi)


class RecordingCoordinates:
    def __init__(self, options):
        self.target = resolve(options.advanced.target)
        if minimized(self.target.window.hwnd):
            raise TargetUnavailable("Restore the target window before relative recording")
        self.frame = geometry(self.target.window.hwnd)
        mode = "scaled" if options.advanced.coordinates == "scaled" else "client"
        self.options = replace(options, advanced=replace(options.advanced, origin=self.frame, coordinates=mode))

    def __call__(self, x, y):
        root = self.target.window.hwnd
        if (not self.target.valid() or minimized(root)
                or ancestor(window_at(W.POINT(x, y)), 2) != root):
            return None
        current = geometry(root)
        if self.options.advanced.coordinates == "scaled":
            sx, sy = self.frame[2] / current[2], self.frame[3] / current[3]
        else:
            sx = sy = self.frame[4] / current[4]
        return (round((x - current[0]) * sx) + self.frame[0],
                round((y - current[1]) * sy) + self.frame[1])


def managed_focus(target):
    info = GUIInfo(size=C.sizeof(GUIInfo))
    if gui_info(target.thread, C.byref(info)) and info.focus and ancestor(info.focus, 2) == target.window.hwnd:
        return info.focus
    return target.hwnd


def deliver(hwnd, message, wp=0, lp=0, *, method="send", timeout=250):
    C.set_last_error(0)
    if method == "post":
        succeeded = post_message(hwnd, message, wp, lp)
        result = None
    else:
        value = ULONG_PTR()
        succeeded = send_timeout(hwnd, message, wp, lp, 0x23, timeout, C.byref(value))
        result = value.value
    if not succeeded:
        code = C.get_last_error()
        raise OSError(f"{'PostMessage' if method == 'post' else 'SendMessageTimeout'} "
                      f"failed for HWND 0x{hwnd:X}, message 0x{message:04X} (Windows code {code})")
    return result
