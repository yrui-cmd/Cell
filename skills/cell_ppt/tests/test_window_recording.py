import unittest
from pathlib import Path
import sys
from types import SimpleNamespace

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
