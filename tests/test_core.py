from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event as ThreadEvent
from time import perf_counter_ns
import json
import unittest

from app.core.editing import cap_pauses, move_rows, rebase
from app.core.events import Event, NS, PlaybackOptions, ns_text, parse_seconds, validate_sequence
from app.core.hotkeys import bindings, parse_hotkey
from app.core.player import Player
from app.core.recorder import Recorder, read_journal
from app.core.timing import scaled_offsets, total_ns
from app.services.backup import snapshot
from app.services.preferences import DEFAULT
from app.storage.repository import Repository
from app.storage.transfer import document, export_file, import_file, parse_document


class EventTests(unittest.TestCase):
    def test_round_trip_and_exact_nanoseconds(self):
        event = Event(1_234_567_891, "key_down", code=163, scan=29, extended=True)
        self.assertEqual(Event(**json.loads(json.dumps(event.to_dict()))), event)
        self.assertEqual(parse_seconds(ns_text(event.t_ns)), event.t_ns)
        self.assertEqual(parse_seconds("0.000000001"), 1)

    def test_invalid_events_and_reversed_sequence(self):
        for args in ((123, "script"), (2**63, "move"), (False, "move"), (0, "button_down", 6)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                Event(*args)
        with self.assertRaises(ValueError):
            validate_sequence([Event(1, "move"), Event(0, "move")])

    def test_scaled_absolute_offsets_and_total(self):
        sequence = [Event(value, "move") for value in (0, 123, 10_000_004, NS)]
        self.assertEqual(scaled_offsets(sequence, 0.1), [0, 1230, 100000040, 10 * NS])
        self.assertEqual(scaled_offsets(sequence, 2.5), [0, 49, 4_000_001, 400_000_000])
        self.assertEqual(total_ns(NS, PlaybackOptions(repeats=3, lead_ms=250, gap_ms=100)), 3_450_000_000)
        self.assertIsNone(total_ns(NS, PlaybackOptions(repeats=0)))

    def test_edit_moves_preserve_slots_and_trim_rebases(self):
        events = [Event(index * NS, "move", x=index) for index in range(5)]
        moved, selection = move_rows(events, [1, 2], 1)
        self.assertEqual([e.x for e in moved], [0, 3, 1, 2, 4])
        self.assertEqual(selection, [2, 3])
        self.assertEqual([e.t_ns for e in moved], [e.t_ns for e in events])
        self.assertEqual([e.t_ns for e in rebase(events[2:])], [0, NS, 2 * NS])
        self.assertEqual([e.t_ns for e in cap_pauses(events, 101)], [0, 101, 202, 303, 404])

    def test_conflicts_ignore_case_and_modifier_order(self):
        self.assertEqual(parse_hotkey(" shift + ctrl + f8 "), (frozenset({"Ctrl", "Shift"}), 119))
        with self.assertRaisesRegex(ValueError, "conflict"):
            bindings({"record": "Ctrl+Shift+F8", "macro:1": "shift+ctrl+f8"})
        with self.assertRaises(ValueError):
            parse_hotkey("Ctrl+Ctrl+F7")


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.repo = Repository(self.root / "library.sqlite3")
        self.addCleanup(self.repo.close)
        self.events = [Event(73, "move", x=-100, y=42), Event(81, "wheel", x=-100, y=42, dy=-120)]

    def test_macros_save_load_and_trash(self):
        with self.repo.transaction():
            identity = self.repo.create("Тест", self.events, tags="Редактор", favorite=True, journal="a.jsonl")
            self.assertEqual(self.repo.create("Ignored", journal="a.jsonl"), identity)
        self.assertEqual(self.repo.events(identity), self.events)
        self.assertEqual(self.repo.list("favorites", "РЕДАКТОР")[0].id, identity)
        self.assertEqual(self.repo.macro(identity).duration, 81)
        with self.repo.transaction():
            self.repo.update(identity, deleted=1)
        self.assertEqual(self.repo.list(), [])
        self.assertEqual(self.repo.list("trash")[0].id, identity)
        with self.repo.transaction():
            self.repo.update(identity, deleted=None)
        self.assertEqual(self.repo.list()[0].name, "Тест")

    def test_folders_move_cycle_and_delete(self):
        with self.repo.transaction():
            parent = self.repo.folder("Work")
            child = self.repo.folder("Nested", parent)
            identity = self.repo.create("Click", self.events, folder=child)
        with self.assertRaises(ValueError), self.repo.transaction():
            self.repo.move_folder(parent, child)
        with self.repo.transaction():
            self.repo.remove_folder(child)
        self.assertEqual(self.repo.macro(identity).folder, parent)
        self.assertEqual(self.repo.list("folder", folder=parent)[0].id, identity)

    def test_import_export_and_validation(self):
        options = PlaybackOptions(speed=0.25, repeats=12, relative=True)
        with self.repo.transaction():
            identity = self.repo.create("Wheel", self.events, options=options, hotkey="Ctrl+F10")
        data = document(self.repo, [identity])
        path = self.root / "macro.json"
        export_file(path, data)
        [decoded] = import_file(path)
        self.assertEqual(decoded["options"], options)
        self.assertEqual(decoded["events"], self.events)
        self.assertEqual(decoded["hotkey"], "Ctrl+F10")
        data["macros"][0]["events"].reverse()
        with self.assertRaises(ValueError):
            parse_document(json.dumps(data))

    def test_large_recording_and_online_backup(self):
        events = [Event(index * 127 + 1, "move", x=index % 1920, y=index % 1080) for index in range(120_000)]
        with self.repo.transaction():
            identity = self.repo.create("Large", events)
        path = self.root / "snapshot.sqlite3"
        snapshot(self.repo.path, path)
        copy = Repository(path)
        try:
            self.assertEqual(copy.macro(identity).count, 120_000)
            self.assertEqual(copy.events(identity), events)
        finally:
            copy.close()


class Device:
    def __init__(self):
        self.actions = []
        self.received = ThreadEvent()
        self.raise_on = None

    def send(self, event, position=True):
        if event.kind == self.raise_on:
            raise OSError("test device failed")
        self.actions.append((event, position))
        self.received.set()

    def cursor(self):
        return 800, -50


class PlayerTests(unittest.TestCase):
    def setUp(self):
        self.device = Device()
        self.done = ThreadEvent()
        self.result = None

        def finish(result):
            self.result = result
            self.done.set()

        self.player = Player(self.device, finish)
        self.addCleanup(self.stop_player)

    def stop_player(self):
        self.player.stop()
        self.player.join()

    def test_stop_wakes_long_wait_and_releases_keys_and_buttons(self):
        events = [Event(0, "key_down", 65, 30), Event(0, "button_down", 4, x=10, y=20), Event(30 * NS, "move")]
        self.player.start(events, PlaybackOptions(lead_ms=0, gap_ms=0))
        self.assertTrue(self.device.received.wait(1))
        import time

        deadline = time.monotonic() + 1
        while len(self.device.actions) < 2 and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertEqual(len(self.device.actions), 2)
        self.player.stop()
        self.assertTrue(self.done.wait(1))
        self.assertTrue(self.result.stopped)
        self.assertEqual([(event.kind, position) for event, position in self.device.actions],
                         [("key_down", True), ("button_down", True), ("button_up", False), ("key_up", False)])

    def test_error_releases_held_key(self):
        self.device.raise_on = "move"
        self.player.start([Event(0, "key_down", 162, 29), Event(0, "move")], PlaybackOptions(lead_ms=0))
        self.assertTrue(self.done.wait(1))
        self.assertIn("test device failed", self.result.error)
        self.assertEqual(self.device.actions[-1][0].kind, "key_up")

    def test_relative_playback_repeats_and_releases(self):
        self.player.start(
            [Event(0, "move", x=-120, y=100), Event(0, "button_down", 1, x=-110, y=120)],
            PlaybackOptions(lead_ms=0, gap_ms=1, repeats=2, relative=True),
        )
        self.assertTrue(self.done.wait(1))
        self.assertEqual(self.result.count, 4)
        self.assertEqual([(event.kind, event.x, event.y) for event, _ in self.device.actions[:3]],
                         [("move", 800, -50), ("button_down", 810, -30), ("button_up", 810, -30)])

    def test_pause_resume_and_stop_before_first_event(self):
        self.player.start([Event(0, "move")], PlaybackOptions(lead_ms=250))
        self.player.toggle_pause()
        self.assertEqual(self.player.snapshot()[1], True)
        self.assertFalse(self.device.received.wait(0.28))
        self.player.toggle_pause()
        self.assertTrue(self.device.received.wait(1))
        self.assertTrue(self.done.wait(1))
        self.player.start([Event(0, "move")], PlaybackOptions(lead_ms=2000))
        self.done.clear()
        self.player.stop()
        self.assertTrue(self.done.wait(1))
        self.assertEqual(self.result.count, 0)

    def test_asynchronous_load_and_cancel(self):
        loading, resume = ThreadEvent(), ThreadEvent()

        def load():
            loading.set()
            resume.wait(1)
            return [Event(0, "key_down", 65)]

        self.player.start(load, PlaybackOptions(lead_ms=0))
        self.assertTrue(loading.wait(1))
        self.player.stop()
        resume.set()
        self.assertTrue(self.done.wait(1))
        self.assertEqual(self.device.actions, [])


class RecorderTests(unittest.TestCase):
    def test_journal_filters_control_chord_hold_and_recovers_partial_tail(self):
        with TemporaryDirectory() as directory:
            recorder = Recorder(self.fail)
            recorder.start(Path(directory), DEFAULT)
            tick = recorder.start_ns + 30
            recorder.capture(tick, "key_down", False, code=162, scan=29)
            recorder.control(tick + 1, {162})
            recorder.capture(tick + 2, "key_up", False, code=162, scan=29)
            recorder.capture(tick + 3, "key_down", False, code=65, scan=30)
            recorder.capture(tick + 4, "key_up", False, code=65, scan=30)
            recorder.capture(tick + 5, "key_down", True, code=80, scan=25)
            path, events = recorder.finish()
            self.assertEqual(events, [Event(33, "key_down", 65, 30), Event(34, "key_up", 65, 30)])
            with path.open("a", encoding="utf-8") as file:
                file.write('{"t_ns":')
            self.assertEqual(read_journal(path), events)

    def test_synthetic_mouse_release_uses_last_recorded_position(self):
        with TemporaryDirectory() as directory:
            recorder = Recorder(self.fail)
            recorder.start(Path(directory), DEFAULT)
            tick = recorder.start_ns + 100
            recorder.capture(tick, "button_down", False, code=1, x=200, y=400)
            recorder.capture(tick + 1, "move", False, x=-50, y=440)
            _, events = recorder.finish()
            self.assertEqual(events[-1].kind, "button_up")
            self.assertEqual((events[-1].x, events[-1].y), (-50, 440))
