from contextlib import closing
import ctypes as C
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app.core import windows
from app.core.events import Event
from app.core.recorder import Recorder, recorded_options
from app.services.preferences import DEFAULT
from app.storage.repository import Repository
from app.storage.transfer import document, parse_document


class RelativeMouseTests(unittest.TestCase):
    def test_recording_switches_between_camera_and_menu_without_duplicate_events(self):
        packet = windows.RawMouseInput()
        cursor = windows.CursorInfo(flags=0, handle=None, point=windows.W.POINT(40, 50))

        def get_raw(handle, command, output, size, header_size):
            C.memmove(output, C.byref(packet), C.sizeof(packet))
            return C.sizeof(packet)

        def mouse_message(message, x, y, data=0, flags=0):
            mouse = windows.MOUSE(point=windows.W.POINT(x, y), data=data, flags=flags)
            hooks._mouse(0, message, C.addressof(mouse))

        with TemporaryDirectory() as directory:
            root = Path(directory)
            recorder = Recorder(self.fail)
            recorder.start(root, DEFAULT | {"raw_mouse": True, "playback": {"advanced": {"mode": "background"}}})
            hooks = windows.WindowsHooks(recorder, self.fail, self.fail)
            with patch.multiple(windows, get_raw=get_raw, cursor_info=lambda: cursor,
                                foreground=lambda: None, window_at=lambda _: None, next_hook=lambda *_: 0):
                packet.mouse.dx, packet.mouse.dy = 11, -5
                hooks._raw_mouse(0)  # Injected packet, without a device handle.
                packet.header.device = 1
                packet.mouse.flags = windows.MOUSE_MOVE_ABSOLUTE
                hooks._raw_mouse(0)
                packet.mouse.flags = 0
                mouse_message(0x200, 40, 50)
                packet.mouse.buttons = 0x0001
                hooks._raw_mouse(0)
                mouse_message(0x201, 40, 50)

                cursor.flags, cursor.handle = 1, 2
                packet.mouse.dx, packet.mouse.dy = -3, 7
                hooks._raw_mouse(0)
                mouse_message(0x200, 120, 150, flags=1)  # Injected movement.
                mouse_message(0x200, 125, 157)
                mouse_message(0x202, 125, 157)
                mouse_message(0x201, 131, 166)
                mouse_message(0x20A, 131, 166, (-120 & 0xFFFF) << 16)
                mouse_message(0x202, 131, 166)

                cursor.flags, cursor.handle = 0, None
                mouse_message(0x200, 40, 50)
                hooks._raw_mouse(0)
            path, events = recorder.finish()

            self.assertEqual([e.kind for e in events], [
                "move_relative", "button_down", "move", "button_up", "button_down", "wheel", "button_up", "move_relative",
            ])
            self.assertEqual([(e.dx, e.dy) for e in (events[0], events[-1])], [(11, -5), (-3, 7)])
            self.assertTrue(events[1].at_cursor)
            self.assertEqual([(e.x, e.y, e.at_cursor) for e in events[2:-1]], [
                (125, 157, False), (125, 157, False), (131, 166, False), (131, 166, False), (131, 166, False),
            ])
            self.assertEqual(events[5].dy, -120)
            self.assertEqual(recorded_options(path).advanced.mode, "global")
            with closing(Repository(root / "library.sqlite3")) as repository:
                macro_id = repository.create("Game", events)
                self.assertEqual(repository.events(macro_id), events)
                self.assertEqual(parse_document(json.dumps(document(repository, [macro_id])))[0]["events"], events)

    def test_sampling_preserves_pending_deltas_before_clicks_and_stop(self):
        with TemporaryDirectory() as directory:
            recorder = Recorder(self.fail)
            recorder.start(Path(directory), DEFAULT | {"raw_mouse": True, "mouse_interval": 10})
            now = recorder.start_ns
            recorder.capture(now, "move_relative", False, x=4, y=5, dx=4, dy=2)
            recorder.capture(now + 1, "move_relative", False, x=4, y=5, dx=6, dy=-1)
            recorder.capture(now + 2, "move_relative", False, x=4, y=5, dx=3, dy=-1)
            recorder.capture(now + 3, "button_down", False, x=4, y=5, code=1, at_cursor=True)
            recorder.capture(now + 4, "move_relative", False, x=4, y=5, dx=-8, dy=5)
            recorder.capture(now + 5, "move", False, x=124, y=85)
            recorder.capture(now + 6, "move_relative", False, x=4, y=5, dx=10, dy=3)
            recorder.capture(now + 7, "move_relative", False, x=4, y=5, dx=2, dy=-7)
            _, events = recorder.finish()
        self.assertEqual(events[:-1], [
            Event(0, "move_relative", dx=4, dy=2), Event(2, "move_relative", dx=9, dy=-2),
            Event(3, "button_down", code=1, at_cursor=True), Event(4, "move_relative", dx=-8, dy=5),
            Event(5, "move", x=124, y=85), Event(6, "move_relative", dx=10, dy=3),
            Event(7, "move_relative", dx=2, dy=-7),
        ])
        self.assertEqual(events[-1].kind, "button_up")
        self.assertTrue(events[-1].at_cursor)

    def test_send_input_uses_relative_packets_and_keeps_clicks_at_cursor(self):
        packets = []

        def send(count, inputs, size):
            for index in range(count):
                packet = inputs[index].payload.mouse
                packets.append((packet.flags, packet.x, packet.y, C.c_long(packet.data).value))
            return count

        device = windows.WindowsDevice()
        metrics = {76: -800, 77: -600, 78: 1600, 79: 1200}
        with patch.multiple(windows, send_input=send, metric=metrics.__getitem__):
            device.send(Event(0, "move_relative", dx=51, dy=-33))
            device.send(Event(1, "button_down", code=1, at_cursor=True))
            device.send(Event(2, "wheel", x=0, y=0, dy=-120))
        self.assertEqual(packets, [
            (0x2001, 51, -33, 0), (0x0002, 0, 0, 0), (0xE001, 32768, 32768, 0), (0x0800, 0, 0, -120),
        ])
