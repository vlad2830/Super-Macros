"""Inspectable Win32 test application for background input."""
import argparse
import ctypes as C
from ctypes import wintypes as W
import json
from time import perf_counter_ns

from app.core.targets import foreground, minimized
from app.core.windows import LRESULT, api, enable_dpi, get_message, module_handle, user

PROCEDURE = C.WINFUNCTYPE(LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
TRACE = {0x100, 0x101, 0x102, 0x104, 0x105, 0x200, 0x201, 0x202, 0x203, 0x204,
         0x205, 0x206, 0x207, 0x208, 0x209, 0x20A, 0x20B, 0x20C, 0x20D, 0x20E}


class WindowClass(C.Structure):
    _fields_ = [("style", W.UINT), ("proc", PROCEDURE), ("class_extra", C.c_int),
                ("window_extra", C.c_int), ("instance", W.HINSTANCE), ("icon", W.HICON),
                ("cursor", W.HANDLE), ("brush", W.HBRUSH), ("menu", W.LPCWSTR), ("name", W.LPCWSTR)]


register = api(user, "RegisterClassW", W.ATOM, C.POINTER(WindowClass))
create = api(user, "CreateWindowExW", W.HWND, W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
             C.c_int, C.c_int, C.c_int, C.c_int, W.HWND, W.HMENU, W.HINSTANCE, C.c_void_p)
default = api(user, "DefWindowProcW", LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
translate = api(user, "TranslateMessage", W.BOOL, C.POINTER(W.MSG))
dispatch = api(user, "DispatchMessageW", LRESULT, C.POINTER(W.MSG))
quit_loop = api(user, "PostQuitMessage", None, C.c_int)
show_window = api(user, "ShowWindow", W.BOOL, W.HWND, C.c_int)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--title", default="Super-Macros Input Test")
    parser.add_argument("--state", choices=("active", "inactive", "minimized"), default="inactive")
    args = parser.parse_args()
    enable_dpi()

    def report(**values):
        print(json.dumps(values), flush=True)

    @PROCEDURE
    def handle(hwnd, message, wp, lp):
        if message in TRACE:
            report(hwnd=hwnd, message=message, wp=wp, lp=lp, ns=perf_counter_ns(),
                   minimized=bool(minimized(hwnd)), active=hwnd == foreground())
            return 0
        if message == 0x111 and wp & 0xFFFF == 301:
            report(action="button-click", hwnd=hwnd, ns=perf_counter_ns())
        if message == 2:
            quit_loop(0)
            return 0
        return default(hwnd, message, wp, lp)

    module = module_handle(None)
    name = "SuperMacrosTestWindow"
    cls = WindowClass(8, handle, 0, 0, module, None, None, 6, None, name)
    if not register(C.byref(cls)):
        raise C.WinError(C.get_last_error())
    hwnd = create(0, name, args.title, 0x00CF0000, 80, 90, 560, 400, None, None, module, None)
    if not hwnd:
        raise C.WinError(C.get_last_error())
    edit = create(0x200, "EDIT", "", 0x50010080, 295, 15, 225, 28, hwnd, 300, module, None)
    control = create(0, "BUTTON", "Test button", 0x50010000, 295, 50, 180, 34, hwnd, 301, module, None)
    show_window(hwnd, {"active": 5, "inactive": 4, "minimized": 7}[args.state])
    report(ready=hwnd, edit=edit, control=control)
    msg = W.MSG()
    while get_message(C.byref(msg), None, 0, 0) > 0:
        translate(C.byref(msg))
        dispatch(C.byref(msg))


if __name__ == "__main__":
    main()
