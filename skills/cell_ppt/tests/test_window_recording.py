import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from window_recording import matches_preview_title, bound_window


class WindowBindingTests(unittest.TestCase):
    def test_hidden_extension_and_similarly_named_windows(self):
        for title in ("PPT-replay-123.pptx - PowerPoint", "PPT-replay-123 - PowerPoint"):
            self.assertTrue(matches_preview_title(title, "PPT-replay-123.pptx"))
        for title in (
            "PPT-replay-1234 - PowerPoint",
            "PPT-replay-123.pptx.bak - PowerPoint",
            "Other - PowerPoint",
        ):
            self.assertFalse(matches_preview_title(title, "PPT-replay-123.pptx"))

    def test_bound_window_is_independent_of_focus_but_checks_run_and_pid(self):
        info = {"job_id": "job", "run_id": "run", "hwnd": 10, "pid": 20}
        state = {"job_id": "job", "run_id": "run", "copy": "PPT-replay-123.pptx"}
        gui = SimpleNamespace(
            IsWindow=lambda h: h == 10, GetWindowText=lambda h: "PPT-replay-123 - PowerPoint"
        )
        proc = SimpleNamespace(GetWindowThreadProcessId=lambda h: (1, 20))
        self.assertEqual(bound_window(info, state, gui, proc), 10)
        for field, value in (("run_id", "old"), ("job_id", "other"), ("hwnd", 11), ("pid", 21)):
            with self.assertRaises((RuntimeError, ValueError)):
                bound_window(dict(info, **{field: value}), state, gui, proc)


class RecordingLayerTests(unittest.TestCase):
    def setUp(self):
        self.binding = dict(job_id="job", run_id="run", hwnd=10, pid=20, player_pid=21)
        self.info = dict(self.binding, menu=11, cursor=12)
        self.gui = SimpleNamespace(
            error=OSError,
            GetForegroundWindow=lambda: 11,
            IsWindowVisible=lambda h: h in (11, 12),
            GetWindow=lambda h, flag: 10 if flag == 4 else 0,
            GetClassName=lambda h: "Static" if h == 12 else "Net UI Tool Window",
            GetWindowText=lambda h: "Cell PPT Native Cursors",
        )
        self.proc = SimpleNamespace(GetWindowThreadProcessId=lambda h: (1, 21 if h == 12 else 20))

    def layers(self, **values):
        from recording_layers import bound_layers

        return bound_layers(self.binding, dict(self.info, **values), self.gui, self.proc)

    def test_accepts_only_bound_handles_in_native_z_order(self):
        self.assertEqual(list(self.layers().items()), [("menu", 11), ("cursor", 12)])
        for key in self.binding:
            self.assertEqual(self.layers(**{key: 0}), {})
        self.gui.GetForegroundWindow = lambda: 10
        self.assertEqual(self.layers(), {"cursor": 12})
        self.assertEqual(self.layers(cursor=True), {})
        self.gui.GetForegroundWindow = lambda: 99
        self.assertEqual(self.layers(), {})

    def test_rejects_wrong_owner_pid_class_and_surface_title(self):
        self.gui.GetWindowText = lambda h: "An unrelated window"
        self.assertEqual(self.layers(), {"menu": 11})
        self.proc.GetWindowThreadProcessId = lambda h: (1, 500)
        self.assertEqual(self.layers(), {})
        self.setUp()
        self.gui.GetWindow = lambda h, flag: 99
        self.assertEqual(self.layers(), {})
        self.setUp()
        self.gui.GetClassName = lambda h: "ApplicationFrameWindow"
        self.assertEqual(self.layers(), {})
        self.setUp()
        self.gui.GetWindow = lambda h, flag: (_ for _ in ()).throw(OSError("closed"))
        self.assertEqual(self.layers(), {})

    def test_incomplete_multi_window_recording_blocks_delivery(self):
        from recording_layers import RecordingLayers

        layers = RecordingLayers.__new__(RecordingLayers)
        layers.frames = {"cursor": 0, "menu": 0}
        layers.menu_opened = False
        layers.verify(False)
        with self.assertRaisesRegex(RuntimeError, "pointer"):
            layers.verify(True)
        layers.frames["cursor"] = 2
        layers.verify(True)
        layers.menu_opened = True
        with self.assertRaisesRegex(RuntimeError, "dropdown"):
            layers.verify(True)
        layers.frames["menu"] = 1
        layers.verify(True)

    def test_only_real_layer_pixels_in_editor_are_blended(self):
        import numpy as np
        from recording_layers import composite, frame_bounds

        pixels = np.full((8, 12, 3), 200, dtype=np.uint8)
        original = pixels.copy()
        view = (2, 1, 8, 6)
        bounds = frame_bounds((-2, -2, 18, 14), 16, 12)
        self.assertEqual(bounds, (0, 0, 16, 12))
        bgra = np.zeros((4, 6, 4), dtype=np.uint8)
        self.assertFalse(composite(pixels, view, bounds, bgra, (-2, 0, 4, 4)))
        bgra[:] = (30, 10, 0, 128)
        self.assertFalse(composite(pixels, view, bounds, bgra, (16, 0, 22, 4)))
        self.assertTrue(composite(pixels, view, bounds, bgra, (-2, 0, 4, 4)))
        original[1:3, 2:4] = (130, 110, 100)
        np.testing.assert_array_equal(pixels, original)


class LayerLifecycleTests(unittest.TestCase):
    """Exercise the real writer-side loop without a Windows desktop or Office."""

    def setUp(self):
        from recording_layers import RecordingLayers

        self.foreground = 11
        self.gui = SimpleNamespace(
            error=OSError,
            GetForegroundWindow=lambda: self.foreground,
            IsWindowVisible=lambda h: True,
            GetWindow=lambda h, flag: 10,
            GetClassName=lambda h: "Static" if h == 12 else "Net UI Tool Window",
            GetWindowText=lambda h: "Cell PPT Native Cursors",
            GetWindowRect=lambda h: (0, 0, 2, 2),
        )
        process = SimpleNamespace(GetWindowThreadProcessId=lambda h: (1, 21 if h == 12 else 20))
        self.start = Mock()
        modules = patch.dict(
            sys.modules,
            win32gui=self.gui,
            win32process=process,
            windows_capture=SimpleNamespace(WindowsCapture=self.capture),
        )
        modules.start()
        self.addCleanup(modules.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        binding = dict(job_id="job", run_id="run", hwnd=10, pid=20, player_pid=21)
        self.layers = RecordingLayers(folder.name, binding)
        self.addCleanup(self.layers.close)
        self.layers.path.write_text(json.dumps(dict(binding, menu=11, cursor=12)), "utf8")
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.cursor_ready = threading.Event()

    def capture(self, window_hwnd, **options):
        session = SimpleNamespace()
        session.event = lambda fn: setattr(session, fn.__name__, fn)

        def start():
            if window_hwnd == 12:
                self.send_frame(session, 12)
                self.cursor_ready.set()
                return SimpleNamespace(is_finished=lambda: True)
            return self.start(session)

        session.start_free_threaded = start
        return session

    @staticmethod
    def send_frame(session, value):
        control = Mock()
        session.on_frame_arrived(SimpleNamespace(frame_buffer=[value]), control)
        return control

    def render(self):
        def blend(dst, view, bounds, image, rect):
            dst.extend(image)
            return True

        with patch("recording_layers.composite", blend):
            return self.layers.render([], None, None)

    def test_stalled_menu_stop_does_not_block_cursor_or_next_menu(self):
        stopping = threading.Event()
        ready = threading.Event()

        def stop():
            stopping.set()
            self.release.wait(5)

        def start(session):
            self.send_frame(session, self.start.call_count)
            ready.set()
            return SimpleNamespace(is_finished=lambda: False, stop=stop)

        self.start.side_effect = start
        self.render()
        self.assertTrue(ready.wait(2) and self.cursor_ready.wait(2))
        self.assertEqual(self.render(), [1, 12])
        previous = self.layers.active["menu"]
        self.foreground = 10
        self.assertEqual(self.render(), [12])
        self.assertTrue(stopping.wait(2))
        self.assertEqual(self.render(), [12])
        self.foreground = 11
        ready.clear()
        self.render()
        self.assertTrue(ready.wait(2))
        self.assertEqual(self.render(), [2, 12])
        self.assertTrue(previous.worker.is_alive())
        self.assertIsNone(previous.latest)

    def test_blocked_start_is_bounded_and_late_frame_is_rejected(self):
        opening = threading.Event()

        def start(session):
            opening.set()
            self.release.wait(5)
            return SimpleNamespace(is_finished=lambda: True)

        self.start.side_effect = start
        self.layers.MAX_RETIRING_PER_ROLE = 1
        self.render()
        self.assertTrue(opening.wait(2) and self.cursor_ready.wait(2))
        old = self.layers.active["menu"]
        old.started -= 10
        for _ in range(12):
            self.assertEqual(self.render(), [12])
        self.assertEqual(self.start.call_count, 1)
        self.assertTrue(old.worker.is_alive())
        control = self.send_frame(self.start.call_args.args[0], 77)
        control.stop.assert_called_once_with()
        self.assertIsNone(old.latest)
        self.release.set()
        old.worker.join(2)
        self.assertFalse(old.worker.is_alive())
        self.render()
        self.assertIsNot(self.layers.active["menu"], old)

    def test_disappearing_capture_item_retries_without_a_thread_exception(self):
        self.start.side_effect = Exception("Failed to convert item to `GraphicsCaptureItem`")
        with patch("threading.excepthook") as failure:
            self.render()
            first = self.layers.active["menu"]
            first.worker.join(2)
            self.assertFalse(first.worker.is_alive())
            self.assertTrue(first.closed.is_set())
            failure.assert_not_called()
        self.assertTrue(self.cursor_ready.wait(2))
        self.start.side_effect = lambda session: SimpleNamespace(is_finished=lambda: True)
        self.assertEqual(self.render(), [12])
        self.assertIsNot(self.layers.active["menu"], first)

    def test_closed_popup_is_reacquired_only_while_still_bound(self):
        ready = threading.Event()

        def start(session):
            self.send_frame(session, 7)
            ready.set()
            return SimpleNamespace(is_finished=lambda: True)

        self.start.side_effect = start
        self.render()
        self.assertTrue(ready.wait(2) and self.cursor_ready.wait(2))
        first = self.layers.active["menu"]
        self.start.call_args.args[0].on_closed()
        self.assertIsNone(first.latest)
        self.render()
        self.assertIsNot(self.layers.active["menu"], first)
        self.foreground = 99
        self.assertEqual(self.render(), [])
        self.assertFalse(self.layers.active)
        self.layers.close()
        self.assertFalse(any(self.layers.retiring.values()))
