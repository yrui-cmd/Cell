"""Exercise the live ribbon, pacing cues and native reveal stream off screen."""

from pathlib import Path
import sys
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import Mock, patch

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_AUTO_SHAPE_TYPE, MSO_CONNECTOR
from pptx.oxml import parse_xml
from pptx.oxml.ns import nsdecls
from pptx.util import Pt

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from cursor_overlay import CursorOverlay
from cursor_ribbon import Action, Ribbon, catalog
from swarm_playback import PreparedPage, configure_preview_window, fit_preview, page_stream
from swarm_motion import COLORS
from powerpoint_drawing import Drawing


class RibbonTests(unittest.TestCase):
    def layer(self):
        slide = Obj(Shapes=Obj(Range=Mock()))
        layer = CursorOverlay(slide, 560, 320, COLORS)
        layer.editor = Mock()
        layer.editor.report.return_value = {}
        self.addCleanup(layer.close)
        layer.surface = Mock(slide_bounds=(100, 200, 1220, 840))
        return layer

    @patch("swarm_playback.time.sleep")
    def test_native_layout_narrows_the_pane_before_fitting_once(self, sleep):
        class LiveView:
            def __init__(self, editor):
                self.editor, self.measurements = editor, []
                self.Zoom = 70

            @property
            def ZoomToFit(self):
                return self.fitting

            @ZoomToFit.setter
            def ZoomToFit(self, requested):
                self.fitting = requested
                if requested:
                    self.measurements.append(self.editor.SplitHorizontal)
                    self.Zoom = 165

        app = Mock()
        app.CommandBars.GetPressedMso.return_value = False
        for initial in (16, 8, 6, 0):
            with self.subTest(original_width=initial):
                w = Obj(
                    Activate=Mock(),
                    Panes=Mock(),
                    SplitHorizontal=initial,
                    SplitVertical=95,
                    WindowState=1,
                )
                w.View = LiveView(w)
                for _ in range(2):
                    configure_preview_window(app, w)
                self.assertEqual(w.View.measurements, [min(initial, 8)] * 2)
                self.assertEqual(w.SplitVertical, 95)
                self.assertEqual(w.View.Zoom, 158)
                self.assertFalse(w.View.ZoomToFit)
                self.assertEqual((w.WindowState, w.ViewType), (3, 9))

    def test_locked_or_missing_pane_still_fits(self):
        class Locked:
            @property
            def SplitHorizontal(self):
                raise RuntimeError("Office layout is locked")

        w = Locked()
        w.View = Obj(Zoom=80)
        fit_preview(w)
        self.assertEqual(w.View.Zoom, 77)
        self.assertFalse(w.View.ZoomToFit)

    def test_real_presentation_menu_metadata_is_read_only(self):
        deck = Presentation()
        s = deck.slides.add_slide(deck.slide_layouts[6])
        shape = s.shapes.add_shape(MSO_AUTO_SHAPE_TYPE.OVAL, 0, 0, Pt(24), Pt(24))
        shape.fill.solid()
        shape.fill.fore_color.rgb = RGBColor(18, 71, 201)
        shape.text = "Aa"
        shape.text_frame.paragraphs[0].runs[0].font.size = Pt(17.5)
        table = s.shapes.add_table(3, 8, 0, 0, Pt(240), Pt(75))
        line = s.shapes.add_connector(MSO_CONNECTOR.ELBOW, 0, 0, Pt(120), Pt(87))
        box = s.shapes.add_shape(MSO_AUTO_SHAPE_TYPE.RECTANGLE, 0, 0, Pt(10), Pt(30))
        box._element.spPr.append(
            parse_xml(
                '<a:gradFill %s><a:gsLst><a:gs pos="0"><a:srgbClr val="1122AA"/></a:gs>'
                '<a:gs pos="100000"><a:srgbClr val="007788"/></a:gs></a:gsLst></a:gradFill>'
                % nsdecls("a")
            )
        )
        group = s.shapes.add_group_shape([box])
        original = s._element.xml
        actions = catalog(deck)[str(s.slide_id)]
        self.assertEqual(
            actions[shape.shape_id], (Action("shape", ("oval", "1247C9")), Action("text", 17.5))
        )
        self.assertEqual(actions[table.shape_id][0], Action("table", (3, 8)))
        self.assertEqual(actions[line.shape_id][0], Action("line", 2))
        self.assertEqual(actions[group.shape_id][0], Action("arrange", ("1122AA", "007788")))
        self.assertEqual(original, s._element.xml)

    def bridge(self):
        office = Mock(
            buttons={
                "size": (130, 80),
                "font": (312, 80),
                "shape": (450, 80),
                "fill": (523, 80),
                "arrange": (642, 80),
            },
            popup=None,
        )

        def open_menu(tool):
            office.popup = 777
            return {
                "bounds": [100, 96, 470, 482],
                "rows": [["矩形", 174, 200], ["20", 210, 232], ["白色, 背景 1", 155, 220]],
            }

        office.open.side_effect = open_menu
        office.dismiss.side_effect = lambda: setattr(office, "popup", None)
        office.focused.return_value = True
        office.call.return_value = {"applied": True}
        return office

    def test_office_only_no_menu_on_missing_controls(self):
        office = self.bridge()
        office.buttons.clear()
        bar = Ribbon(office)
        self.assertFalse(bar.reserve(1, Action("text", 20), 1))
        self.assertFalse(hasattr(bar, "paint"))
        office.open.assert_not_called()
        office.buttons["shape"] = (450, 80)
        self.assertTrue(bar.reserve(1, Action("line", 2), 1))
        office.open.side_effect = lambda tool: {}
        self.assertIsNone(bar.open())
        self.assertEqual(bar.visits, 0)
        self.assertFalse(bar.apply_exact(True))

    def test_only_exact_controls_on_our_selected_scratch_object(self):
        office = self.bridge()
        bar = Ribbon(office)
        action = Action("shape", ("rect", "FFFFFF"))
        self.assertTrue(bar.reserve(1, action, 1))
        self.assertFalse(bar.reserve(3, Action("text"), 2))
        self.assertEqual(bar.button(), (450, 80))
        self.assertEqual(bar.open(), (174, 200))
        self.assertFalse(bar.apply_exact(True))
        bar.close(20)
        self.assertTrue(bar.reserve(3, action, 30))
        self.assertEqual(bar.open(), (155, 220))
        self.assertFalse(bar.apply_exact(False))
        self.assertTrue(bar.apply_exact(True))
        office.call.assert_called_once_with("white 2")
        bar.close(50)
        self.assertIsNone(office.popup)
        self.assertTrue(bar.reserve(3, Action("text", 20.0), 70))
        self.assertEqual(bar.open(), (210, 232))
        office.focused.return_value = False
        self.assertFalse(bar.apply_exact(True))
        office.focused.return_value = True
        self.assertTrue(bar.apply_exact(True))
        office.call.assert_called_with("size 1 20")
        self.assertEqual((bar.visits, bar.colors, bar.selections), (3, 1, 1))
        bar.close(78)
        self.assertFalse(bar.reserve(3, Action("text", 18), 80))
        bar = Ribbon(office)
        self.assertTrue(bar.reserve(3, Action("text", 18), 80))
        bar.open()
        self.assertFalse(bar.apply_exact(True))
        self.assertEqual(office.call.call_count, 2)

    def test_uia_pixels_are_slide_relative(self):
        layer = self.layer()
        layer.set_insets(100, 200, 0)
        target = (450, 80)
        tip = layer.pointers[0]
        tip.Left, tip.Top = layer.screen_point(target)
        self.assertLess(tip.Top, 0)
        self.assertEqual(layer.project(tip.Left, tip.Top), target)
        self.assertEqual(layer.slide_point(target), (tip.Left, tip.Top))
        tip.Visible = -1
        layer.publish()
        self.assertEqual(layer.last_snapshot[0][0], target)

    def test_native_edit_requires_live_window(self):
        layer = self.layer()
        layer.surface = None
        layer.pointers[0].Visible = -1
        with self.assertRaisesRegex(RuntimeError, "pointer surface"):
            layer.publish()

    def test_cache_uses_office_utf16_positions(self):
        from swarm_playback import cache_text_steps

        chars = Mock(return_value=Obj(BoundLeft=11, BoundWidth=4, BoundTop=10, BoundHeight=10))
        box = Obj(TextFrame=Obj(TextRange=Obj(Characters=chars)))
        steps = cache_text_steps(box, "中文🧬A")
        self.assertEqual(
            [call.args for call in chars.call_args_list], [(1, 1), (2, 1), (3, 2), (5, 1)]
        )
        self.assertEqual(steps[0], ("中", 15.0, 17.1))
        self.assertEqual("".join(row[0] for row in steps), "中文🧬A")

    def test_only_straight_unrotated_lines_extend_between_actual_endpoints(self):
        from swarm_playback import slide_plan

        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        rect = slide.shapes.add_shape(MSO_AUTO_SHAPE_TYPE.RECTANGLE, 0, 0, Pt(42), Pt(19))
        ids = [rect.shape_id]
        for kind in [MSO_CONNECTOR.STRAIGHT, MSO_CONNECTOR.ELBOW, MSO_CONNECTOR.STRAIGHT]:
            line = slide.shapes.add_connector(kind, Pt(87), Pt(42), Pt(12), Pt(20))
            ids.append(line.shape_id)
        line.rotation = 38
        key = str(slide.slide_id)
        frames, connectors = slide_plan(deck, {key: ids})
        self.assertEqual(frames[key], {ids[0]})
        self.assertEqual(connectors[key], {ids[1]: ((87.0, 42.0), (12.0, 20.0))})

    def test_native_shape_growth_selection_and_cleanup(self):
        helpers = []
        slide = Obj(SlideID=24)
        editor = Drawing(slide, helpers)
        draft = Obj(Type=1, Id=77, Width=190.0, Height=78.0, Delete=Mock(), Select=Mock())
        source = Mock()
        source.Duplicate.return_value.Item.return_value = draft
        self.assertIs(editor.begin(4, source, 25, 40), draft)
        self.assertEqual((draft.Width, draft.Height, draft.Left, draft.Top), (1.0, 1.0, 25, 40))
        editor.grow(4, 152, 93)
        self.assertEqual((draft.Width, draft.Height), (152, 93))
        editor.extend_line(4, (25, 74), (198, 50))
        self.assertEqual((draft.Width, draft.Height, draft.Left, draft.Top), (173, 24, 25, 50))
        editor.begin(4, source, 25, 40)
        source.Duplicate.assert_called_once()
        selection = Mock(ShapeRange=Obj(Count=1, Item=lambda i: draft))
        editor.window = Obj(Selection=selection, View=Obj(Slide=slide))
        self.assertTrue(editor.select(draft))
        editor.window.View.Slide = Obj(SlideID=25)
        editor.unselect()
        selection.Unselect.assert_not_called()
        editor.finish(4)
        draft.Delete.assert_called_once()
        self.assertFalse(helpers)
        self.assertFalse(editor.drafts)

    def test_only_the_temporary_table_is_empty_during_growth(self):
        def table():
            cells = {(i, j): Obj(Shape=Obj(TextFrame=Obj(TextRange=Obj(Text="Point"))))
                     for i in (1, 2) for j in (1, 2, 3)}
            return Obj(Rows=Obj(Count=2), Columns=Obj(Count=3), Cell=lambda i, j: cells[i, j])

        draft = Obj(Type=19, Table=table(), Delete=Mock())
        original = Mock(Table=table())
        original.Duplicate.return_value.Item.return_value = draft
        editor = Drawing(None, [])
        self.assertIs(editor.begin(3, original, 17, 41), draft)
        editor.grow(3, 200, 90)
        for row in (1, 2):
            for column in (1, 2, 3):
                self.assertEqual(draft.Table.Cell(row, column).Shape.TextFrame.TextRange.Text, "")
                self.assertEqual(original.Table.Cell(row, column).Shape.TextFrame.TextRange.Text, "Point")
        editor.finish(3)
        draft.Delete.assert_called_once()
        original.Delete.assert_not_called()

    def test_native_text_is_written_in_the_editor(self):
        runs = Mock(return_value=Obj(Count=0))
        source = Obj(TextFrame=Obj(TextRange=Obj(Runs=runs)))
        text = Obj(Text="old")
        text.InsertAfter = Mock(side_effect=lambda part: setattr(text, "Text", text.Text + part))
        box = Obj(TextFrame=Obj(TextRange=text))
        editor = Drawing(None, [])
        editor.prepare_text(4, source, box)
        self.assertEqual(text.Text, "")
        value = "现场A🌊"
        for i, c in enumerate(value, 1):
            editor.append(4, c)
            self.assertEqual(text.Text, value[:i])
        editor.verify_text(4, value)
        self.assertEqual(text.InsertAfter.call_count, len(value))
        self.assertEqual(editor.text[4].offset, 6)
        self.assertEqual(editor.report()["verified_text_boxes"], 1)

    def test_office_worker_targets_a_single_window_without_global_input(self):
        src = (ROOT / "scripts/powerpoint_controls.ps1").read_text("utf-8-sig")
        self.assertIn("Net UI Tool Window", src)
        self.assertIn("PPTFrameClass", src)
        self.assertIn("GetWindowThreadProcessId", src)
        for api in ("SetCursorPos", "SendInput", "mouse_event", "SendKeys", "keybd_event"):
            self.assertNotIn(api, src)

    def test_sparse_capture_keeps_a_curve_then_clears_on_idle_and_hide(self):
        layer = self.layer()
        tip = layer.pointers[0]
        tip.Visible, tip.Top = -1, 60
        layer.last_time = 0
        with patch("cursor_overlay.time.perf_counter") as clock:
            for n in range(12):
                clock.return_value = n / 10
                tip.Left = 45 + n * 18
                if n:
                    layer.routes[0] = [(tip.Left - 9, 57)]
                layer.publish()
            tail = layer.last_snapshot[0][1]
            self.assertGreaterEqual(len(tail), 20)
            self.assertLess(tail[0][-1], tail[-1][-1])
            self.assertEqual(tail[-1][1], layer.project(tip.Left, 60))
            self.assertTrue(any(a[1] != b[1] for a, b, _ in tail))
            clock.return_value = 3
            layer.publish()
            self.assertFalse(layer.last_snapshot[0][1])
            tip.Visible = 0
            layer.publish()
            self.assertFalse(layer.histories[0])
            self.assertIsNone(layer.image.getbbox())

    def test_parallel_stream_tracks_native_popup_and_finishes_blank(self):
        layer = self.layer()
        layer.set_insets(100, 200, 0)
        layer.ribbon = Ribbon(self.bridge())
        ids = list(range(1, 13))
        info = {i: (20 + ((i - 1) % 4) * 120, 30 + ((i - 1) // 4) * 95, 85, 52, i, "") for i in ids}
        native = {i: Obj(Visible=0) for i in ids}
        layer.native_by_key = native
        # Simulate a grouped slide on a host that cannot create a COM Range.
        layer.shape_range.side_effect = RuntimeError("range unavailable")
        cues = {i: (Action("shape", ("rect", "FFFFFF")), Action("text")) for i in ids}
        cues[6] = (Action("table", (3, 5)), Action("text"))
        frame = PreparedPage(
            {}, native, info, {}, set(ids), layer, {}, dict(zip(ids, ids)), {}, {}, cues
        )
        metrics, history = {}, []
        with patch("cursor_overlay.time.perf_counter") as clock:
            clock.return_value = layer.last_time
            for _ in page_stream(frame, 560, 320, [], metrics):
                clock.return_value += 1 / 60
                owner = layer.ribbon.owner
                tips = [row[0] for row in layer.last_snapshot if row[0] is not None]
                history.append((len(tips), layer.ribbon.stage))
                if owner is not None and layer.ribbon.stage == "hover":
                    self.assertEqual(layer.ribbon.bridge.popup, 777)
        self.assertTrue(any(a == 12 and b == "flight" for a, b in history))
        self.assertTrue(any(b == "hover" for _, b in history))
        self.assertTrue(all(o.Visible == -1 for o in native.values()))
        self.assertIn("arrange", metrics["menu_actions"])
        self.assertEqual(metrics["menu_visits"], sum(metrics["menu_actions"].values()))
        self.assertEqual(metrics["launch_workers"], 12)
        self.assertEqual(metrics["lead_workers"], 3)
        self.assertEqual(history[-1][0], 0)
        self.assertIsNone(layer.ribbon.owner)
        self.assertIsNone(layer.image.getbbox())
        self.assertTrue(layer.editor.grow.called)
        self.assertIsNone(layer.ribbon.bridge.popup)
        layer.surface.track_popup.assert_called_with(None)


if __name__ == "__main__":
    unittest.main()
