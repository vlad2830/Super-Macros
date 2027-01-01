from dataclasses import asdict, replace
from concurrent.futures import ThreadPoolExecutor
import ctypes as C
from ctypes import wintypes as W
from pathlib import Path
from queue import Empty, Queue
import json
import os
import subprocess
import sys
import threading
from time import monotonic, sleep
import unittest
from uuid import uuid4
from unittest.mock import patch

from app.core.advanced import AdvancedOptions, TargetSpec
from app.core.automation import inspect_elements
from app.core.backends import mapped_client, packed_point
from app.core.events import Event, PlaybackOptions
from app.core.recorder import Recorder, recorded_options
from app.core.runtime import Runtime
from app.core.targets import (
    TargetConflict, Window, child_signature, deliver, enumerate_handles, foreground, geometry, match_windows,
    minimized, parent_class_id, window_details, windows,
)
from app.core.windows import WindowsDevice, enable_dpi, thread_dpi
from app.services.preferences import DEFAULT
from app.storage.transfer import parse_document


class ConfigurationTests(unittest.TestCase):
    def test_legacy_and_advanced_json(self):
        item = {"name": "legacy", "options": {"speed": 2}, "events": [{"t_ns": 10, "kind": "move"}]}
        content = {"format": "super-macros", "version": 1, "macros": [item]}
        [macro] = parse_document(json.dumps(content))
        self.assertEqual(macro["options"].advanced.mode, "global")
        target = TargetSpec(r"C:\Apps\Editor.exe", "Editor", "Document", (("Edit", 300, 0),))
        options = PlaybackOptions(advanced=AdvancedOptions(mode="background", target=target, allow_minimized=False))
        item["options"] = asdict(options)
        item["events"] = [Event(10, "text", text="test").to_dict()]
        [macro] = parse_document(json.dumps(content))
        self.assertEqual(macro["options"], options)
        self.assertEqual(macro["events"][0].text, "test")

    def test_selector_ignores_pid_and_rejects_ambiguity(self):
        spec = TargetSpec(r"C:\Apps\Editor.exe", "Editor", "Document")
        rows = [Window(3, 104, r"c:\apps\editor.exe", "Document", "Editor", "inactive")]
        self.assertEqual(match_windows(spec, rows).hwnd, 3)
        rows.append(replace(rows[0], hwnd=4, pid=106))
        with self.assertRaises(TargetConflict):
            match_windows(spec, rows)

    def test_negative_desktop_coordinates_and_scaling(self):
        origin = (-1600, 50, 800, 600, 96)
        live = (300, 90, 1600, 900, 144)
        self.assertEqual(mapped_client(-1500, 150, origin, live, "scaled"), (200, 150))
        self.assertEqual(mapped_client(-1500, 150, origin, live, "client"), (150, 150))
        self.assertEqual(mapped_client(-1500, 150, None, live, "screen"), (-1800, 60))
        self.assertEqual(packed_point(-1, -2), 0xFFFEFFFF)
        with self.assertRaises(ValueError):
            packed_point(33000, 0)

    def test_auto_only_uses_target_backends(self):
        spec = TargetSpec("app.exe", automation_type=50004)
        options = AdvancedOptions(mode="auto", target=spec)
        self.assertEqual(options.effective_mode([Event(0, "text", text="hello")]), "uia")
        self.assertEqual(options.effective_mode([Event(0, "move")]), "background")

    def test_relative_recording_metadata_survives_journal_recovery(self):
        from tempfile import TemporaryDirectory

        class CaptureFrame:
            options = PlaybackOptions(advanced=AdvancedOptions(
                mode="background", coordinates="client", target=TargetSpec("notepad.exe"),
                record_relative=True, origin=(-800, 44, 500, 300, 144),
            ))

            def __call__(self, x, y):
                return x - 800, y + 44

        with TemporaryDirectory() as directory:
            recorder = Recorder(self.fail)
            frame = CaptureFrame()
            recorder.start(Path(directory), DEFAULT, frame)
            recorder.capture(recorder.start_ns + 5, "move", False, x=20, y=12)
            path, events = recorder.finish()
            self.assertEqual(recorded_options(path), frame.options)
            self.assertEqual((events[0].x, events[0].y), (-780, 56))


class BackgroundIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        enable_dpi()
        thread_dpi(W.HANDLE(-4))

    def setUp(self):
        self.runtime = Runtime()
        self.addCleanup(self.runtime.shutdown)
        self.results = Queue()
        self.runtime.tasks.completed = lambda task, result: self.results.put((task, result))

    def start_fixture(self, state="inactive", title=None):
        title = title or f"Super-Macros Test {uuid4().hex[:8]}"
        process = subprocess.Popen(
            [sys.executable, "-m", "tests.windows_target", "--title", title, "--state", state],
            cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE,
            text=True, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.addCleanup(self.close_process, process)
        messages = Queue()

        def read():
            for line in process.stdout:
                messages.put(json.loads(line))

        threading.Thread(target=read, daemon=True).start()
        ready = messages.get(timeout=8)
        return process, ready, messages

    @staticmethod
    def close_process(process):
        if process.poll() is None:
            process.terminate()
            process.wait(3)
        if process.stdout:
            process.stdout.close()

    def start_macro(self, hwnd, sequence, *, unique=1, mode="background", method="send",
                    child=None, override=None, lead=0):
        spec = window_details(hwnd).spec()
        if child:
            spec = replace(spec, child=child_signature(hwnd, child))
        options = override or AdvancedOptions(mode=mode, method=method, coordinates="client", target=spec)
        return self.runtime.play(sequence, PlaybackOptions(lead_ms=lead, advanced=options),
                                 macro_id=unique, name=f"Test {unique}")

    def result(self):
        return self.results.get(timeout=8)

    def test_background_timing_drag_key_and_text_without_moving_cursor(self):
        _, ready, trace = self.start_fixture()
        hwnd = ready["ready"]
        events = [
            Event(0, "move", x=8, y=11), Event(0, "button_down", 1, x=8, y=11),
            Event(16_000_000, "move", x=12, y=21), Event(22_000_000, "button_up", 1, x=12, y=21),
            Event(80_000_000, "key_down", 65, 30), Event(95_000_000, "key_up", 65, 30),
            Event(120_000_000, "text", text="Ж😀"), Event(145_000_000, "wheel", x=8, y=11, dy=120),
        ]
        def unexpected(*_args, **_kwargs):
            raise AssertionError("Background playback called a physical input API")

        with (patch("app.core.backends.WindowsDevice.send", unexpected),
              patch("app.core.backends.set_cursor", unexpected),
              patch("app.core.backends.activate_window", unexpected),
              patch("app.core.backends.show_window", unexpected)):
            self.start_macro(hwnd, events)
            _, result = self.result()
        self.assertEqual(result.error, "")
        self.assertEqual(result.count, len(events))
        cursor = WindowsDevice().cursor()
        left, top, *_ = geometry(hwnd)
        self.assertNotIn(cursor, {(left + 8, top + 11), (left + 12, top + 21)})
        self.assertNotEqual(foreground(), hwnd)
        packets = [trace.get(timeout=2) for _ in range(11)]
        self.assertEqual([row["message"] for row in packets[:4]], [0x200, 0x201, 0x200, 0x202])
        self.assertEqual(packets[2]["wp"] & 1, 1)
        self.assertEqual(packets[2]["lp"], packed_point(12, 21))
        self.assertEqual(packets[3]["wp"] & 1, 0)
        self.assertEqual(packets[-1]["lp"], packed_point(geometry(hwnd)[0] + 8, geometry(hwnd)[1] + 11))
        interval = packets[-1]["ns"] - packets[0]["ns"]
        self.assertLess(abs(interval - 145_000_000), 85_000_000)

    def test_delivery_minimized_with_post_message_and_double_click(self):
        _, ready, trace = self.start_fixture("minimized")
        hwnd = ready["ready"]
        deadline = monotonic() + 2
        while not minimized(hwnd) and monotonic() < deadline:
            sleep(0.02)
        self.assertTrue(minimized(hwnd))
        sequence = [Event(index * 16_000_000, kind, 1, x=20, y=30)
                    for index, kind in enumerate(("button_down", "button_up", "button_down", "button_up"))]
        self.start_macro(hwnd, sequence, method="post")
        _, result = self.result()
        self.assertEqual(result.error, "")
        rows = [trace.get(timeout=2) for _ in sequence]
        self.assertEqual([row["message"] for row in rows], [0x201, 0x202, 0x203, 0x202])
        self.assertTrue(all(row["minimized"] and not row["active"] for row in rows))

    def test_delivery_to_an_active_test_window(self):
        _, ready, trace = self.start_fixture("active")
        hwnd = ready["ready"]
        if foreground() != hwnd:
            self.skipTest("Windows did not grant foreground focus to the test window")
        self.start_macro(hwnd, [Event(0, "text", text="T")])
        _, result = self.result()
        self.assertEqual(result.error, "")
        self.assertEqual(trace.get(timeout=2)["message"], 0x102)

    def test_parallel_ownership_and_emergency_stop(self):
        _, first, trace1 = self.start_fixture()
        _, second, trace2 = self.start_fixture("minimized")
        events = [Event(0, "key_down", 65, 30), Event(10_000_000_000, "key_up", 65, 30)]
        one = self.start_macro(first["ready"], events, unique=1)
        two = self.start_macro(second["ready"], events, unique=2)
        self.assertEqual(trace1.get(timeout=4)["message"], 0x100)
        self.assertEqual(trace2.get(timeout=4)["message"], 0x100)
        conflict = self.start_macro(first["ready"], events, unique=3)
        task, result = self.result()
        self.assertEqual(task.id, conflict.id)
        self.assertIn("owns target window", result.error)
        self.runtime._dispatch("panic")
        finished = [self.result() for _ in range(2)]
        self.assertEqual({task.id for task, _ in finished}, {one.id, two.id})
        self.assertTrue(all(result.stopped for _, result in finished))
        for trace in (trace1, trace2):
            packets = [trace.get(timeout=2), trace.get(timeout=2)]
            self.assertEqual([row["message"] for row in packets], [0x102, 0x101])

    def test_target_loss_stops_or_reconnects_by_selector(self):
        process, first, trace = self.start_fixture()
        original = window_details(first["ready"])
        settings = AdvancedOptions(mode="background", coordinates="client", target=original.spec(),
                                   reconnect=True, timeout_ms=1500, retries=2)
        sequence = [Event(0, "move", x=20, y=20), Event(1_100_000_000, "move", x=21, y=22)]
        self.start_macro(first["ready"], sequence, override=settings)
        self.assertEqual(trace.get(timeout=2)["message"], 0x200)
        self.close_process(process)
        __, renewed, second_trace = self.start_fixture(title=original.title)
        self.assertNotEqual(first["ready"], renewed["ready"])
        _, result = self.result()
        self.assertEqual(result.error, "")
        self.assertEqual(second_trace.get(timeout=2)["lp"], packed_point(21, 22))

    def test_closed_target_stops_pending_events(self):
        process, ready, trace = self.start_fixture()
        sequence = [Event(0, "move", x=8, y=9), Event(6_000_000_000, "move", x=8, y=10)]
        self.start_macro(ready["ready"], sequence)
        self.assertEqual(trace.get(timeout=2)["message"], 0x200)
        self.close_process(process)
        _, result = self.result()
        self.assertIn("Target window closed", result.error)
        self.assertEqual(result.count, 1)

    def test_standard_edit_child_through_ui_automation(self):
        _, ready, _ = self.start_fixture()
        hwnd = ready["ready"]
        with ThreadPoolExecutor(max_workers=1) as pool:
            match = [item for item in pool.submit(inspect_elements, hwnd).result(5) if item[0] == "300"]
        self.assertEqual(len(match), 1)
        automation_id, _, kind = match[0]
        spec = replace(window_details(hwnd).spec(), automation_id=automation_id, automation_type=kind)
        advanced = AdvancedOptions(mode="uia", target=spec)
        self.start_macro(hwnd, [Event(0, "text", text="UI Automation ✓")], override=advanced)
        task, result = self.result()
        self.assertEqual(result.error, "")
        self.assertEqual(task.backend.backend.confirmed, 1)
        self.assertEqual(self.read_text(ready["edit"]), "UI Automation ✓")

    def test_ui_automation_invoke_calls_standard_button(self):
        _, ready, trace = self.start_fixture()
        hwnd = ready["ready"]
        with ThreadPoolExecutor(max_workers=1) as pool:
            match = [item for item in pool.submit(inspect_elements, hwnd).result(5) if item[0] == "301"]
        self.assertEqual(len(match), 1)
        automation_id, _, kind = match[0]
        spec = replace(window_details(hwnd).spec(), automation_id=automation_id, automation_type=kind)
        self.start_macro(hwnd, [Event(0, "invoke")], override=AdvancedOptions(mode="uia", target=spec))
        _, result = self.result()
        self.assertEqual(result.error, "")
        self.assertEqual(trace.get(timeout=2)["action"], "button-click")

    def test_classic_notepad_background_text(self):
        program = Path(os.environ["SystemRoot"]) / "System32" / "notepad.exe"
        startup = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=4)
        process = subprocess.Popen([str(program)], startupinfo=startup)
        self.addCleanup(self.close_process, process)
        deadline = monotonic() + 4
        edit = None
        while monotonic() < deadline:
            target = next((window for window in windows() if window.pid == process.pid), None)
            if target:
                edit = next((item for item in enumerate_handles(target.hwnd) if parent_class_id(item)[0] == "Edit"), None)
                if edit:
                    break
            if process.poll() is not None:
                break
            sleep(0.1)
        if not edit:
            self.skipTest("Classic Notepad is unavailable on this Windows installation")
        self.assertEqual(self.read_text(edit), "")
        before = foreground()
        self.start_macro(target.hwnd, [Event(0, "text", text="Super-Macros test")], child=edit)
        _, result = self.result()
        self.assertEqual(result.error, "")
        self.assertEqual(self.read_text(edit), "Super-Macros test")
        self.assertEqual(foreground(), before)

    @staticmethod
    def read_text(hwnd):
        value = C.create_unicode_buffer(256)
        deliver(hwnd, 0xD, len(value), C.addressof(value))
        return value.value
