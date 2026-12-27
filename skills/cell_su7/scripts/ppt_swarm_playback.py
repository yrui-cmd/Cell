"""Cell native PowerPoint reconstruction preview, adapted from the local Cell PPT player.

Stages an isolated single-slide copy, then expands graphic frames and reveals
editable lettering through temporary native PowerPoint helpers.
"""

import json
import math
import time
from pathlib import Path
from hashlib import sha256
from contextlib import contextmanager
from pptx import Presentation
from typing import NamedTuple

from cursor_overlay import CursorOverlay
from cursor_ribbon import Action, OfficeBridge, Ribbon, catalog
from powerpoint_drawing import Drawing
from path_speed import TracePacer, display_scale, trace_speed
from path_trace import contour_prefix, drawable_trace
from swarm_motion import COLORS, FRAMES_PER_SECOND, ease, flight, frame_budget, leaders

SKILL_ID = Path(__file__).resolve().parents[1].name.replace("_", "-")
WORKER_COUNT = len(COLORS)
FRAME_DELAY = 1 / FRAMES_PER_SECOND


class PreparedPage(NamedTuple):
    texts: dict
    graphics: dict
    info: dict
    clones: dict
    paste_assets: set
    pointers: list
    bubbles: list
    boxes: list
    frame_ids: set
    presenter: object = None
    text_steps: dict = None
    shape_keys: dict = None
    clone_keys: dict = None
    traces: dict = None
    connectors: dict = None
    actions: dict = None


def cache_text_steps(source, clone, full, *, insert=False):
    source_range = source.TextFrame.TextRange
    target = clone.TextFrame2.TextRange._oleobj_
    characters_id = target.GetIDsOfNames("Characters")
    result = []
    for offset, units, character, syllable in character_steps(full):
        bounds = source_range.Characters(offset, units)
        x = float(bounds.BoundLeft) + float(bounds.BoundWidth)
        y = float(bounds.BoundTop) + float(bounds.BoundHeight) * .71
        if insert:
            result.append((character, syllable, x, y, None, None))
            continue
        character_range = target.InvokeTypes(characters_id, 0, 2, (9, 0),
                                             ((3, 49), (3, 49)), offset, units)
        font = character_range.InvokeTypes(character_range.GetIDsOfNames("Font"), 0, 2, (9, 0), ())
        fill = font.InvokeTypes(font.GetIDsOfNames("Fill"), 0, 2, (9, 0), ())
        result.append((character, syllable, x, y, fill, fill.GetIDsOfNames("Transparency")))
    return result


def split_path_sequence(sequence):
    """Split source order into twelve contiguous, nearly equal slices."""
    parts = []
    for index in range(WORKER_COUNT):
        start = index * len(sequence) // WORKER_COUNT
        stop = (index + 1) * len(sequence) // WORKER_COUNT
        parts.append(sequence[start:stop])
    return parts


def preview_has_focus(gui, preview_hwnd):
    if not gui.IsWindow(preview_hwnd):
        raise RuntimeError("The PowerPoint preview window was closed")
    foreground = gui.GetForegroundWindow()
    if not foreground:
        return False
    try:
        return gui.GetAncestor(foreground, 2) == preview_hwnd and not gui.IsIconic(preview_hwnd)
    except Exception as error:
        if error.args and error.args[0] == 1400:
            return False
        raise


def matches_preview_title(title, path):
    path = Path(path)
    return any(title.startswith(name + " - ") for name in (path.name, path.stem))


def fit_preview(window, *, native=False):
    """Set the editor layout once, before any pointers or native edits appear."""
    if native:
        # Narrow only a wide thumbnail pane. Respect a smaller or collapsed
        # pane, even when playing a previous copy again.
        try:
            if window.SplitHorizontal > 8:
                window.SplitHorizontal = 8
                time.sleep(.12)
        except Exception:
            # Some Office layouts do not expose a resizable thumbnail pane.
            pass
    window.View.ZoomToFit = True
    fitted_zoom = window.View.Zoom
    window.View.ZoomToFit = False
    # Leave a small margin for real selection handles on all four sides.
    window.View.Zoom = max(10, round(fitted_zoom * .96)) if native else fitted_zoom


def configure_preview_window(app, window, fullscreen=True, *, native=False):
    """Prepare the editor before revealing anything; HideRibbon is a toggle."""
    window.Activate()
    if native:
        if fullscreen:
            app.WindowState = 3
            window.WindowState = 3
        # Normal editor view exposes both the native ribbon and the slide pane.
        for control in ('HideRibbon', 'MinimizeRibbon'):
            try:
                if app.CommandBars.GetPressedMso(control):
                    app.CommandBars.ExecuteMso(control)
                    time.sleep(.18)
            except Exception:
                # Older Office versions may omit one of these controls.
                pass
        window.ViewType = 9
        if fullscreen:
            app.WindowState = 3
            window.WindowState = 3
        time.sleep(.24)
        try:
            window.Panes.Item(2).Activate()
        except Exception:
            pass
        fit_preview(window, native=True)
        time.sleep(.20)
        return
    window.WindowState = 3
    window.ViewType = 1
    if fullscreen:
        # Maximizing only DocumentWindow leaves the outer application window small.
        app.WindowState = 3
        if not app.CommandBars.GetPressedMso("HideRibbon"):
            app.CommandBars.ExecuteMso("HideRibbon")
        # Ribbon changes can restore the application's previous normal bounds.
        app.WindowState = 3
        if not app.CommandBars.GetPressedMso("HideRibbon"):
            raise RuntimeError("PowerPoint did not enter the full-screen editor")
    fit_preview(window)


def request_preview_foreground(window, gui, hwnd):
    """Try once at startup; Windows may require a user or desktop-tool activation."""
    window.Activate()
    try:
        gui.SetForegroundWindow(hwnd)
    except gui.error:
        pass


def wait_for_start(gate, cancel, timeout=900):
    deadline = time.monotonic() + timeout
    while not gate.exists():
        if cancel.exists():
            raise RuntimeError("Playback cancelled before starting")
        if time.monotonic() >= deadline:
            raise RuntimeError("Playback start signal did not arrive")
        time.sleep(0.05)


def is_frame_shape(shape):
    """Recognize native rectangles, including rounded rectangles from SVG tracing."""
    if int(shape.shape_type) in {3, 6, 11, 13, 19, 28, 29}:
        return True
    geometry = shape._element.find("{http://schemas.openxmlformats.org/presentationml/2006/main}spPr")
    if geometry is None:
        return False
    drawing = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    if int(shape.shape_type) == 17:
        fill = any(geometry.find(drawing + kind) is not None
                   for kind in ("solidFill", "gradFill", "pattFill", "blipFill"))
        line = geometry.find(drawing + "ln")
        return fill or (line is not None and line.find(drawing + "noFill") is None)
    preset = geometry.find(drawing + "prstGeom")
    if preset is not None and "rect" in preset.get("prst", "").lower():
        return True
    if shape.has_text_frame and shape.text.strip() and shape.fill.type is not None:
        return True
    paths = geometry.findall(drawing + "custGeom/" + drawing + "pathLst/" + drawing + "path")
    if len(paths) != 1:
        return False
    commands = list(paths[0])
    if not 5 <= len(commands) <= 48 or commands[-1].tag != drawing + "close":
        return False
    horizontal = vertical = False
    previous = None
    all_points = paths[0].findall(".//" + drawing + "pt")
    extent_x = max(int(point.get("x")) for point in all_points) - min(int(point.get("x")) for point in all_points)
    extent_y = max(int(point.get("y")) for point in all_points) - min(int(point.get("y")) for point in all_points)
    for command in commands:
        points = command.findall(drawing + "pt")
        if not points:
            continue
        coordinates = [tuple(int(point.get(key)) for key in ("x", "y")) for point in points]
        point = coordinates[-1]
        if command.tag in {drawing + "lnTo", drawing + "cubicBezTo"} and previous is not None:
            horizontal |= (all(abs(value[1] - previous[1]) <= extent_y * 0.015 for value in coordinates)
                           and abs(point[0] - previous[0]) >= extent_x * 0.05)
            vertical |= (all(abs(value[0] - previous[0]) <= extent_x * 0.015 for value in coordinates)
                         and abs(point[1] - previous[1]) >= extent_y * 0.05)
        previous = point
    return horizontal and vertical


def prepare_manifest(source, destination, *, fullscreen=True, wait_for_start=False,
                     mode="drag", max_cursor_cm_per_second=None, stop_file=None):
    import uuid
    from prepare_path_playback import prepare

    source, destination = Path(source).resolve(), Path(destination).resolve()
    if mode not in ("drag", "trace"):
        raise ValueError(f"Unknown playback mode {mode}")
    if mode != "trace" and max_cursor_cm_per_second is not None:
        raise ValueError("The cursor speed limit is available in Trace mode")
    limit = trace_speed(max_cursor_cm_per_second) if mode == "trace" else None
    # Check dependencies before staging a hidden file or opening PowerPoint.
    import win32com.client
    import pypinyin

    original = Presentation(source)
    width, height = original.slide_width, original.slide_height
    targets, frames = {}, {}
    for slide in original.slides:
        page = str(slide.slide_id)
        targets[page] = [shape.shape_id for shape in slide.shapes]
        frames[page] = [shape.shape_id for shape in slide.shapes
                        if shape.width >= 12 * 12700 and shape.height >= 3 * 12700
                        and shape.width * shape.height < width * height * 0.9
                        and is_frame_shape(shape)]
    prepare(source, destination)
    state = {
        "job_id": SKILL_ID, "run_id": uuid.uuid4().hex,
        "source": str(source), "copy": str(destination),
        "copy_sha256": sha256(destination.read_bytes()).hexdigest(),
        "targets": targets, "frame_ids": frames,
        "fullscreen": bool(fullscreen), "wait_for_start": bool(wait_for_start), "mode": mode,
    }
    if stop_file is not None:
        state["stop_file"] = str(Path(stop_file).resolve())
    if limit is not None:
        state["max_cursor_cm_per_second"] = limit
    manifest = destination.with_suffix(".playback.json")
    manifest.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return manifest


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-pptx", required=True, type=Path)
    parser.add_argument("--output-pptx", required=True, type=Path)
    parser.add_argument("--mode", choices=("drag", "trace"), default="drag",
                        help="Expand frames or follow the native vector contours")
    parser.add_argument("--max-cursor-cm-per-second", type=trace_speed,
                        help="Trace cursor speed ceiling, greater than 0 and at most 3 cm/s (default 3)")
    parser.add_argument("--stop-file", type=Path, help="Cancel when the original job is stopped")
    parser.add_argument("--windowed", action="store_true",
                        help="Use the current editor layout without requesting full screen")
    parser.add_argument("--wait-for-start", action="store_true",
                        help="Prepare the view, then wait for the start file in window-ready.json")
    args = parser.parse_args()
    if args.max_cursor_cm_per_second is not None and args.mode != "trace":
        parser.error("--max-cursor-cm-per-second requires --mode trace")
    return run(prepare_manifest(
        args.input_pptx, args.output_pptx, fullscreen=not args.windowed,
        wait_for_start=args.wait_for_start, mode=args.mode,
        max_cursor_cm_per_second=args.max_cursor_cm_per_second, stop_file=args.stop_file,
    ))


BUSY_ERRORS = {-2147418111, -2147417846}


def com_retry(action, timeout=8.0):
    """Retry only explicit RPC busy/rejected calls; other failures stay visible."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return action()
        except Exception as error:
            if (
                getattr(error, "hresult", None) not in BUSY_ERRORS
                or time.monotonic() >= deadline
            ):
                raise
            time.sleep(0.04)


class ComObject:
    """Bounded busy-call recovery for nested Office objects and methods."""

    def __init__(self, obj):
        object.__setattr__(self, "_obj", obj)

    def __getattr__(self, name):
        value = com_retry(lambda: getattr(self._obj, name))
        if name == "_oleobj_":
            return value
        if hasattr(value, "_oleobj_"):
            return wrap_com(value)
        if callable(value):
            return lambda *a, **kw: wrap_com(com_retry(lambda: value(*a, **kw)))
        return wrap_com(value)

    def __setattr__(self, name, value):
        com_retry(lambda: setattr(self._obj, name, value))

    def __iter__(self):
        for n in range(1, self.Count + 1):
            yield self.Item(n)


def wrap_com(value):
    return ComObject(value) if hasattr(value, "_oleobj_") else value


def rgb(h):
    return int(h[:2], 16) + (int(h[2:4], 16) << 8) + (int(h[4:], 16) << 16)


def character_steps(text):
    from pypinyin import lazy_pinyin

    syllables = lazy_pinyin(text, errors=lambda chars: list(chars))
    if len(syllables) != len(text):
        raise ValueError("Pinyin character mapping is incomplete")
    offset = 1
    for char, syllable in zip(text, syllables):
        units = len(char.encode("utf-16-le")) // 2
        yield offset, units, char, syllable
        offset += units


def advance(streams):
    """Advance every independent cursor once, rather than drain one cursor first."""
    active = []
    for stream in streams:
        try:
            next(stream)
            active.append(stream)
        except StopIteration:
            pass
    return active


def content_signature(path):
    def shape(s):
        result = [
            s.shape_id,
            s.name,
            int(s.shape_type),
            *[round(v / 12700, 2) for v in (s.left, s.top, s.width, s.height)],
            round(s.rotation, 2),
        ]
        if s.has_text_frame:
            result.append(
                [
                    [
                        p.text,
                        [
                            [
                                r.text,
                                r.font.name,
                                r.font.size,
                                r.font.bold,
                                r.font.italic,
                            ]
                            for r in p.runs
                            if r.text
                        ],
                    ]
                    for p in s.text_frame.paragraphs
                ]
            )
        if s.shape_type == 6:
            result.append([shape(child) for child in s.shapes])
        return result

    return [[shape(s) for s in page.shapes] for page in Presentation(path).slides]


def validate_targets(deck, targets):
    slides = {str(s.SlideID): s for s in deck.Slides}
    if not isinstance(targets, dict):
        raise ValueError("Invalid playback targets")
    mapped = {}
    for page, ids in targets.items():
        if page not in slides or len(ids) != len(set(ids)):
            raise ValueError("Invalid playback slide or duplicate element")
        shapes = {s.Id: s for s in slides[page].Shapes}
        if any(type(i) is not int or i not in shapes for i in ids):
            raise ValueError("Preview element is missing")
        if any(shapes[i].Visible for i in ids):
            raise ValueError("Preview content must be hidden before opening")
        mapped[page] = [shapes[i] for i in ids]
    return slides, mapped


@contextmanager
def exclusive_playback():
    import win32event, win32api

    handle = win32event.CreateMutex(None, False, r"Local\CellPptElementPlayback")
    locked = False
    try:
        locked = win32event.WaitForSingleObject(handle, 0) in (0, 128)
        if not locked:
            raise RuntimeError("A PowerPoint playback session is already running")
        yield
    finally:
        if locked:
            win32event.ReleaseMutex(handle)
        win32api.CloseHandle(handle)


def quick_connectors(deck):
    """Use native geometry, including flipV, for straight connectors. Do not infer elbow paths."""
    return {str(s.slide_id): {sh.shape_id: trace for sh in s.shapes
                              if int(sh.shape_type) == 9 and (trace := drawable_trace(sh)) is not None}
            for s in Presentation(deck).slides}


def cache_picture_preview(shape, sid, presenter):
    """Ask PowerPoint to render the picture as cropped in the native document."""
    from PIL import Image
    path = Path(presenter.directory.name) / f"picture-{sid}.png"
    try:
        shape.Export(str(path), 2)
        with Image.open(path) as source:
            source.thumbnail((720, 540))
            presenter.thumbnails[sid] = source.convert("RGBA")
    except Exception:
        # Linked pictures and older Office builds may only support an empty drag box.
        pass


def prepare_page(slide, shapes, W, H, helpers, frame_ids, *, traces=None, connectors=None, actions=None, native=False):
    """Build helpers while the presentation has no window, never on page entry."""
    # Cache COM properties once. Keep all geometry inside the slide bounds.
    texts, graphics, info, clones, text_steps = {}, {}, {}, {}, {}
    editor = Drawing(slide, helpers) if native and traces is None else None
    paste_assets = set()
    for ordinal, shape in enumerate(shapes, 1):
        sid = shape.Id
        x, y, w, h = map(float, (shape.Left, shape.Top, shape.Width, shape.Height))
        text = (
            shape.TextFrame.TextRange.Text
            if shape.HasTextFrame and shape.TextFrame.HasText
            else ""
        )
        info[sid] = (x, y, w, h, ordinal, text)
        if text.strip():
            texts[sid] = shape
            clone = shape.Duplicate().Item(1)
            helpers.append(clone)
            clone.Visible = 0
            clone.Left, clone.Top = x, y
            clones[sid] = clone
            if editor:
                text_steps[sid] = cache_text_steps(shape, clone, text, insert=True)
                editor.prepare_text(sid, shape, clone)
            else:
                clone.TextFrame2.TextRange.Font.Fill.Transparency = 1.0
                text_steps[sid] = cache_text_steps(shape, clone, text)
        else:
            graphics[sid] = shape
            # Pictures, linked pictures, grouped illustrations, charts/tables and SVGs.
            if int(shape.Type) in {3, 6, 11, 13, 19, 28, 29}:
                paste_assets.add(sid)
        if text.strip() and sid in frame_ids:
            graphics[sid] = shape
    if editor:
        # PowerPoint recalculates its viewport the first time an overhanging
        # title has a non-empty line. Reserve its real text bounds, without
        # visible ink, before fitting the editor. A blank rectangle cannot
        # reserve line metrics. Remove the helper with the other drafts.
        for sid, source in texts.items():
            x, y, w, h = info[sid][:4]
            if x>=0 and y>=0 and x+w<=W and y+h<=H:
                continue
            marker = source.Duplicate().Item(1)
            helpers.append(marker)
            marker.Name = 'SU7_EditorBounds'
            marker.Left, marker.Top = x, y
            marker.Line.Visible = 0
            marker.Fill.Visible = 0
            marker.Shadow.Visible = 0
            marker.TextFrame2.TextRange.Font.Fill.Transparency = 1.
            marker.Visible = -1
    presenter = CursorOverlay(slide, W, H, COLORS, trace_mode=traces is not None,
                              native_edit=editor is not None)
    presenter.editor = editor
    if presenter.shape is not None:
        helpers.append(presenter.shape)
    if not editor and traces is None and len(paste_assets) <= 32:
        for sid in paste_assets:
            if int(graphics[sid].Type) in (13, 28):
                cache_picture_preview(graphics[sid], sid, presenter)
    shapes = {**graphics, **texts}
    # ZOrderPosition can include members of nested groups. Shapes.Range needs
    # the top-level collection indices, including the temporary text clones.
    positions = {item.Id: n for n,item in enumerate(slide.Shapes, 1)}
    shape_keys = {sid: positions[sid] for sid in shapes}
    clone_keys = {sid: positions[clone.Id] for sid,clone in clones.items()}
    presenter.native_by_key = {positions[s.Id]:s for s in (*shapes.values(), *clones.values())}
    return PreparedPage(texts, graphics, info, clones, paste_assets,
                        presenter.pointers, presenter.bubbles, presenter.boxes,
                        frame_ids, presenter, text_steps, shape_keys, clone_keys, traces, connectors, actions)



def page_stream(prepared, W, H, helpers, metrics, *, pacer=None):
    texts, graphics, info, clones, paste_assets, pointers, bubbles, boxes, frame_ids = prepared[:9]
    graphic_ids = sorted(graphics, key=lambda sid: info[sid][4])
    ordered_ids = sorted(info, key=lambda sid: info[sid][4])
    path_parts = split_path_sequence(ordered_ids)
    graphic_shapes, text_shapes = graphics, texts
    native_shapes = {**graphics, **texts}
    tracing = prepared.traces is not None
    presenter = prepared.presenter
    cues = presenter if hasattr(presenter, "click") else None
    if cues is not None:
        cues.style(leaders(path_parts, set(texts)))
    travel_steps, drag_steps = frame_budget(len(ordered_ids)) if cues else (1, 8)
    connectors = prepared.connectors or {}
    unit = min(W, H) / 540
    animated = cues is not None and not tracing
    small_slide = animated and len(ordered_ids) <= 72
    ribbon = getattr(cues, 'ribbon', None) if animated else None
    editor = getattr(cues, 'editor', None) if animated else None
    actions = prepared.actions or {}
    # A table or an image gives a more informative first tool than a
    # page-sized backdrop. Do not make the remaining workers wait for it.
    starters = [part[0] for part in path_parts if part and part[0] in graphic_shapes]
    preferred = next((sid for kind in ('table','image') for sid in starters
                      if sid in actions and actions[sid][0].tool == kind), None)
    if preferred is None:
        preferred = next((sid for sid in starters
                          if info[sid][2]*info[sid][3] < W*H*.86), None)
    departures = set()
    tick = 0

    def click(i, *, reset=False):
        if cues is not None:
            cues.click(i, reset=reset)

    def move_to(i, target, steps, *, menu=False):
        # Native geometry always owns the tip at touchdown. Only free travel bows.
        pointer = pointers[i]
        start = (float(pointer.Left), float(pointer.Top))
        head = cues.headroom / cues.scale if animated else 0.
        left = cues.leftroom / cues.scale if animated else 0.
        right = cues.rightroom / cues.scale if animated else 0.
        point = (max(-left if menu else 0., min(W+(right if menu else 0.), target[0])),
                 max(-head if menu else 0., min(H, target[1])))
        pointer.Visible = -1
        opening = i in departures
        departures.discard(i)
        if opening:
            steps = max(steps, 27+(i*5)%10)
        distance = math.dist(start,point)
        if animated and distance > .12*max(W,H):
            steps = max(steps, 6)
        start_above = (start[0]+left, start[1]+head)
        end_above = (point[0]+left, point[1]+head)
        def at(t):
            if menu and ribbon.stage == 'hover':
                q = ease(t)
                dx,dy = point[0]-start[0],point[1]-start[1]
                # Sweep through the list, keeping the tip inside the dropdown.
                return (start[0]+dx*q+min(12/cues.scale,abs(dy)*.09)*4*q*(1-q),
                        start[1]+dy*q)
            x,y = flight(start_above, end_above, i, t, W+left+right, H+head, opening=opening)
            return x-left,y-head
        samples = min(10, max(1, math.ceil(distance * (cues.scale if cues else 1) / (steps*17))))
        for n in range(1, steps+1):
            if animated and samples > 1:
                cues.routes[i] = [at((n-1+k/samples)/steps) for k in range(1,samples)]
            pointer.Left, pointer.Top = at(n/steps) if n<steps else point
            yield

    def choose_tool(i, sid, *, text=False):
        if ribbon is None or cues.surface is None:
            return False
        if not ribbon.visits and preferred is not None and tick <= 2 and sid != preferred:
            return False
        if ribbon.visits >= 3 and sum(bool(p.Visible) for p in pointers) < 2:
            return False
        if sid in actions:
            action = actions[sid][int(text)]
        elif text:
            action = Action('text')
        elif sid in connectors:
            action = Action('line',1)
        elif sid in paste_assets:
            action = Action('image',0)
        else:
            action = Action('shape',('rect' if sid in frame_ids else 'path',''))
        if not ribbon.reserve(i,action,tick):
            return False
        try:
            if editor and text:
                if not editor.select(clones[sid]):
                    return False
            elif editor and ribbon.tool in ('fill','outline'):
                x, y = info[sid][:2]
                obj = editor.begin(sid, graphic_shapes[sid], x, y, sid in clones)
                if not editor.select(obj):
                    return False
            yield from move_to(i, cues.screen_point(ribbon.button()), 23, menu=True)
            destination = ribbon.open()
            if not destination:
                return True
            cues.surface.track_popup(ribbon.bridge.popup)
            click(i)
            visits = metrics.setdefault('menu_actions', {})
            visits[ribbon.tool] = visits.get(ribbon.tool,0)+1
            for _ in range(5):
                yield
            if not ribbon.bridge.popup:
                return True
            ribbon.stage = 'hover'
            yield from move_to(i, cues.screen_point(destination), 19, menu=True)
            # Apply only exact values on the verified scratch object.
            if (ribbon.target_size or ribbon.target_white is not None) and editor:
                if ribbon.apply_exact(editor.owns_selection()):
                    click(i)
            for _ in range(10):
                yield
            return True
        finally:
            ribbon.close(tick)
            if cues.surface:
                cues.surface.track_popup(None)
            if editor:
                editor.unselect()

    def launch():
        if not animated:
            return
        active = [i for i,part in enumerate(path_parts) if part]
        if not active:
            return
        cues.arriving = True
        departures.update(active)
        for i in active:
            ptr = pointers[i]
            ptr.Left, ptr.Top = W*.50, H*.51
            ptr.Visible = -1
        metrics.update(launch_workers=len(active),lead_workers=len(cues.badges))
        cues.publish()
        yield

    def show_shape(sid, visible=True, clone=False):
        if prepared.presenter is not None:
            keys = prepared.clone_keys if clone else prepared.shape_keys
            prepared.presenter.show(keys[sid], visible)
        else:
            shape = clones[sid] if clone else native_shapes[sid]
            shape.Visible = -1 if visible else 0

    metrics.update(partition_count=WORKER_COUNT,
                   partition_sizes=[len(part) for part in path_parts],
                   max_active_workers=0)
    if tracing:
        metrics.update(traced_graphics=0, path_trace_frames=0, untraced_graphics=0)
        trace_stride = max(12, min(W, H) / 34)
    drawn, active_kind = set(), {}
    parallel_text_frames = parallel_frames = 0

    def reveal_graphic(sid):
        # A text-bearing frame keeps its hidden-text clone until typing ends.
        show_shape(sid, clone=sid in clones)
        drawn.add(sid)

    def quick_connector(i, sid, trace, steps_to_start):
        p = pointers[i]
        yield from move_to(i, trace.at(0)[0], steps_to_start)
        click(i)
        steps = max(5, drag_steps)
        origin = trace.at(0)[0]
        if editor:
            editor.begin(sid, graphic_shapes[sid], *origin)
        for n in range(1, steps + 1):
            (p.Left, p.Top), prefix = trace.at(ease(n / steps))
            if editor:
                editor.extend_line(sid, origin, (p.Left,p.Top))
            else:
                presenter.trace_paths[i] = prefix
            yield
        presenter.trace_paths[i] = ()
        click(i)
        metrics["drawn_connectors"] = metrics.get("drawn_connectors", 0) + 1

    def graphic_worker(i, queue):
        c = pointers[i]
        bubble = bubbles[i]
        for sid in queue:
            active_kind[i] = "graphic"
            x, y, sw, sh, *_ = info[sid]
            visit = yield from choose_tool(i,sid)
            travel = max(travel_steps,27) if visit else travel_steps
            if animated and sid in connectors:
                yield from quick_connector(i, sid, connectors[sid], travel)
            elif sid in frame_ids or sid in paste_assets:
                yield from move_to(i, (x, y), travel)
                click(i)
                box = boxes[i]
                left, top = max(0, x), max(0, y)
                width = max(1, min(W, x + sw) - left)
                height = max(1, min(H, y + sh) - top)
                box.Left, box.Top = left, top
                box.Width = box.Height = 1
                if editor:
                    editor.begin(sid, graphic_shapes[sid], left, top, sid in clones)
                # Only the pointer and its trail are drawn by SU7. PowerPoint
                # owns the actual shape being expanded on the active slide.
                box.Visible = 0 if editor else -1
                box.thumbnail = sid
                for frame in range(1, drag_steps + 1):
                    progress = ease(frame / drag_steps)
                    current_w, current_h = max(1, width * progress), max(1, height * progress)
                    box.Width, box.Height = current_w, current_h
                    if editor:
                        # Spread COM work across workers on dense slides. The
                        # pointer keeps moving between native resize steps.
                        stride = 3 if len(ordered_ids) > 72 else 1
                        if frame == drag_steps or (frame+i)%stride == 0:
                            editor.grow(sid, current_w, current_h)
                    c.Left = min(W, left + current_w)
                    c.Top = min(H, top + current_h)
                    metrics["graphic_drag_frames"] = metrics.get("graphic_drag_frames", 0) + 1
                    yield
                box.Visible = 0
                box.thumbnail = None
                click(i)
                bubble.Visible = 0
                metrics["dragged_graphics"] = metrics.get("dragged_graphics", 0) + 1
            else:
                yield from move_to(i, (x + sw / 2, y + sh / 2), travel)
                click(i)
            if editor:
                editor.finish(sid)
            reveal_graphic(sid)
            yield
            if small_slide:
                for _ in range(5):
                    yield
        active_kind.pop(i, None)
        bubble.Visible = 0

    def trace_samples(trace, i, cursor):
        if pacer is None:
            steps = max(2, min(26, math.ceil(trace.length / trace_stride)))
            for step in range(steps + 1):
                yield trace.at(step / steps)
            return
        for index, (points, offsets) in enumerate(zip(trace.outlines, trace.distances)):
            yield from pacer.relocate(i, cursor, points[0])
            distance = 0.0
            while True:
                tip, prefix = contour_prefix(points, offsets, distance)
                yield tip, trace.outlines[:index] + (prefix,)
                if distance == offsets[-1]:
                    break
                distance = min(offsets[-1], distance + pacer.step_points)

    def trace_worker(i, sid):
        cursor, box = pointers[i], boxes[i]
        trace = prepared.traces.get(sid)
        if trace is None:
            cursor.Visible = 0
            metrics["untraced_graphics"] += 1
            reveal_graphic(sid)
            yield
            return
        active_kind[i] = "graphic"
        left, top, right, bottom = trace.bounds
        box.Left, box.Top = max(0, left), max(0, top)
        box.Width, box.Height = min(W, right) - box.Left, min(H, bottom) - box.Top
        if box.Width >= 12 and box.Height >= 8 and box.Width * box.Height < W * H * 0.9:
            box.Visible = -1
        previous_part = 0
        for sample in trace_samples(trace, i, cursor):
            if sample is not None:
                tip, outline = sample
                cursor.Left, cursor.Top = tip
                cursor.Visible = -1
                if len(outline) != previous_part:
                    click(i, reset=True)
                    previous_part = len(outline)
                prepared.presenter.trace_paths[i] = outline
                metrics["path_trace_frames"] += 1
            yield
        box.Visible = 0
        prepared.presenter.trace_paths[i] = ()
        metrics["traced_graphics"] += 1
        reveal_graphic(sid)
        active_kind.pop(i, None)

    def text_worker(i, queue):
        c = pointers[i]
        b = bubbles[i]
        for sid in queue:
            if tracing:
                c.Visible = 0
            # Wait for overlapping background graphics to avoid text appearing on an absent card.
            x, y, sw, sh, z, full = info[sid]
            parents = [
                identifier
                for identifier in graphic_ids
                if (
                    lambda a: a[2] > 20
                    and a[3] > 15
                    and a[4] < z
                    and a[0] <= x + 2
                    and a[1] <= y + 2
                    and a[0] + a[2] >= x + sw - 2
                    and a[1] + a[3] >= y + sh - 2
                )(info[identifier])
            ]
            if sid in frame_ids:
                parents.append(sid)
            if animated and i in departures and any(k not in drawn for k in parents):
                # An early text worker can approach its label while the frame
                # expands. It still cannot reveal a letter before its parent.
                active_kind[i] = "waiting"
                yield from move_to(i, (x+sw*.12, y+sh*.42), 30)
            while any(k not in drawn for k in parents):
                active_kind[i] = "waiting"
                c.Visible = 0
                yield
            active_kind[i] = "text"
            steps = prepared.text_steps[sid]
            if steps:
                x, y = steps[0][2:4]
            start = max(0, min(W, x)), max(0, min(H, y))
            if pacer is None:
                visit = yield from choose_tool(i, sid, text=True)
                yield from move_to(i, start, max(travel_steps,27) if visit else travel_steps)
            else:
                yield from pacer.relocate(i, c, start)
                yield
            click(i, reset=tracing)
            show_shape(sid, clone=True)
            bubble_range = b.TextFrame.TextRange
            for ch, py, x, y, fill, transparency_id in steps:
                cx, cy = max(0, min(W, x)), max(0, min(H, y))
                is_han = "\u4e00" <= ch <= "\u9fff"
                if pacer is not None:
                    yield from pacer.move(c, (cx, cy))
                elif animated and (cx < c.Left - 20 * unit or abs(cy-c.Top) > 14 * unit):
                    visit = yield from choose_tool(i, sid, text=True)
                    yield from move_to(i, (cx, cy), 27 if visit else min(18, travel_steps))
                    click(i)
                elif not small_slide:
                    c.Left, c.Top = cx, cy
                if is_han and not editor:
                    b.Left, b.Top = cx + 5*unit, cy - 33*unit
                    bubble_range.Text = py
                    b.Visible = -1
                if small_slide and ch.strip():
                    start_x, start_y = c.Left, c.Top
                    ticks = 3 if is_han else 2
                    for tick in range(1, ticks+1):
                        c.Left = start_x + (cx-start_x) * tick/ticks
                        c.Top = start_y + (cy-start_y) * tick/ticks
                        yield
                elif is_han:
                    yield
                c.Left, c.Top = cx, cy
                if editor:
                    editor.append(sid, ch)
                else:
                    com_retry(lambda: fill.InvokeTypes(
                        transparency_id, 0, 4, (24, 0), ((4, 1),), 0.0
                    ))
                b.Visible = 0
                yield
            if editor:
                editor.verify_text(sid, full)
            show_shape(sid)
            show_shape(sid, visible=False, clone=True)
        active_kind.pop(i, None)
        b.Visible = 0

    def path_worker(i, part):
        if not part:
            return
        if not tracing:
            pointers[i].Visible = -1
            yield
        for sid in part:
            if sid in graphic_shapes:
                if tracing:
                    yield from trace_worker(i, sid)
                else:
                    yield from graphic_worker(i, [sid])
            if sid in text_shapes:
                yield from text_worker(i, [sid])
        pointers[i].Visible = 0
        bubbles[i].Visible = 0
        boxes[i].Visible = 0

    yield from launch()
    agents = [path_worker(index, part) for index, part in enumerate(path_parts)]
    while agents:
        tick += 1
        if animated and tick > 20:
            cues.arriving = False
        agents = advance(agents)
        active_workers = sum(value != "waiting" for value in active_kind.values())
        metrics["max_active_workers"] = max(metrics["max_active_workers"], active_workers)
        if active_workers > 1:
            parallel_frames += 1
        if sum(v == "text" for v in active_kind.values()) > 1:
            parallel_text_frames += 1
        if prepared.presenter is not None:
            if pacer is None:
                prepared.presenter.publish()
            else:
                prepared.presenter.publish(pacer)
        yield
    if cues is not None:
        metrics.update(click_cues=cues.pulse_count, overlay_frames=cues.frame,
                       overlay_fallbacks=cues.fallbacks, fixed_view=True,
                       menu_visits=ribbon.visits if ribbon else 0,
                       native_size_selections=ribbon.selections if ribbon else 0,
                       native_fill_selections=ribbon.colors if ribbon else 0)
    if editor:
        metrics.update(editor.report())
    # Hide only here. Delete in one final cleanup, never during typing.
    for helper in helpers:
        helper.Visible = 0

    metrics.update(
        parallel_frames=parallel_frames, parallel_text_frames=parallel_text_frames
    )
    if pacer is not None:
        metrics.update(cursor_speed_limit_cm_per_second=pacer.speed_cm,
                       peak_cursor_cm_per_second=round(pacer.peak_cm, 5),
                       cursor_speed_calibration=pacer.scale.basis)


def run(manifest):
    import win32com.client, win32gui

    # Fail before opening PowerPoint if the optional platform dependency is missing.
    import pypinyin

    manifest = Path(manifest).resolve()
    state = json.loads(manifest.read_text(encoding="utf-8-sig"))
    stop_file = Path(state["stop_file"]) if state.get("stop_file") else None
    if stop_file and stop_file.exists():
        raise RuntimeError("Playback cancelled before opening the presentation")
    mode = state.get("mode", "drag")
    if mode not in ("drag", "trace"):
        raise ValueError(f"Unknown playback mode {mode}")
    limit = trace_speed(state.get("max_cursor_cm_per_second")) if mode == "trace" else None
    copy, source = Path(state["copy"]).resolve(), Path(state["source"]).resolve()
    if (
        copy.parent != manifest.parent
        or copy == source
        or sha256(copy.read_bytes()).hexdigest() != state["copy_sha256"]
    ):
        raise ValueError("Invalid isolated preview copy")
    original_hash = sha256(source.read_bytes()).hexdigest()
    expected = content_signature(copy)
    traces = None
    if mode == "trace":
        from path_trace import load_traces
        traces = load_traces(copy)
    connectors = {} if mode == "trace" else quick_connectors(copy)
    actions = {} if mode == "trace" else catalog(Presentation(source))
    helpers = {}
    metrics = {}
    app = deck = bridge = None
    presenters = []
    completed = False
    with exclusive_playback():
        try:
            app = wrap_com(win32com.client.Dispatch("PowerPoint.Application"))
            app.Visible = True
            # No visible window while duplicating text or constructing cursor helpers.
            # These COM mutations otherwise repaint and re-fit the active slide repeatedly.
            deck = app.Presentations.Open(str(copy), False, False, False)
            slides, pending = validate_targets(deck, state["targets"])
            pending = {k: v for k, v in pending.items() if v}
            width, height = float(deck.PageSetup.SlideWidth), float(
                deck.PageSetup.SlideHeight
            )
            prepared = {}
            for page in pending:
                helpers[page] = []
                metrics[page] = {}
                prepared[page] = prepare_page(
                    slides[page], pending[page], width, height, helpers[page],
                    set(state["frame_ids"].get(page, [])),
                    traces=traces.get(page, {}) if traces is not None else None,
                    connectors=connectors.get(page, {}), actions=actions.get(page, {}), native=mode=='drag',
                )
                presenters.append(prepared[page].presenter)
            window = deck.NewWindow()
            fullscreen = state.get("fullscreen", True)
            configure_preview_window(app, window, fullscreen, native=mode=="drag")
            if pending:
                window.View.GotoSlide(min(slides[k].SlideIndex for k in pending))
            import win32process
            preview_windows = []
            win32gui.EnumWindows(
                lambda hwnd, _: preview_windows.append(hwnd)
                if matches_preview_title(win32gui.GetWindowText(hwnd), copy) else None,
                None,
            )
            if len(preview_windows) != 1:
                raise RuntimeError("Cannot uniquely identify the PowerPoint preview window")
            preview_hwnd = preview_windows[0]
            start_file = (manifest.parent / f"{copy.stem}.{state['run_id']}.start"
                          if state.get("wait_for_start") else None)
            (manifest.parent / "window-ready.json").write_text(json.dumps({
                "job_id": state["job_id"], "run_id": state["run_id"],
                "hwnd": preview_hwnd,
                "pid": win32process.GetWindowThreadProcessId(preview_hwnd)[1],
                "copy": str(copy), "fullscreen": fullscreen,
                "mode": mode,
                "start_file": str(start_file) if start_file else None,
            }), encoding="utf-8")
            request_preview_foreground(window, win32gui, preview_hwnd)
            if mode == "drag":
                bridge = OfficeBridge(preview_hwnd)
                for presenter in presenters:
                    presenter.editor.window = window
                    presenter.ribbon = Ribbon(bridge)
                if preview_has_focus(win32gui, preview_hwnd):
                    bridge.discover()
            print("ELEMENT_PLAYBACK_EDITOR_OPEN", flush=True)
            if fullscreen:
                print("ELEMENT_PLAYBACK_FULLSCREEN_READY", flush=True)
            if start_file is not None:
                print("ELEMENT_PLAYBACK_WAITING_FOR_START|" + str(start_file), flush=True)
                wait_for_start(start_file, manifest.parent / "playback.cancel")
            if state.get("recording_gate"):
                wait_for_start(manifest.parent / "recording.started",
                               manifest.parent / "playback.cancel")
            streams, pacers = {}, {}
            calibrated_scale = speed_layout = None
            render_samples = {}
            started = time.monotonic()
            waiting = False
            attached = None
            window_layout = None
            last_view_check = 0.0
            active = window
            view = active.View
            slide = view.Slide
            page = str(slide.SlideID)
            while pending:
                if (manifest.parent / "playback.cancel").exists() or (stop_file and stop_file.exists()):
                    raise RuntimeError("Playback cancelled")
                if not (preview_has_focus(win32gui, preview_hwnd) or (bridge and bridge.focused())):
                    if not waiting:
                        if attached is not None:
                            attached.detach()
                            attached = None
                        print("ELEMENT_PLAYBACK_WAITING_FOR_FOREGROUND", flush=True)
                        waiting = True
                    time.sleep(0.1)
                    continue
                if waiting:
                    # A focus change may rebind the surface but must never move the view.
                    print("ELEMENT_PLAYBACK_FOREGROUND_READY", flush=True)
                    waiting = False
                    speed_layout = None
                    last_view_check = 0.0
                if time.monotonic() - last_view_check > 0.25:
                    view = active.View
                    slide = view.Slide
                    page = str(slide.SlideID)
                    layout = (win32gui.GetWindowRect(preview_hwnd), view.Zoom)
                    if window_layout != layout and attached is not None:
                        attached.detach()
                        attached = None
                    window_layout = layout
                    last_view_check = time.monotonic()
                if limit is not None:
                    layout = window_layout
                    if layout != speed_layout:
                        calibrated_scale = display_scale(active, preview_hwnd)
                        speed_layout = layout
                        for pacer in pacers.values():
                            pacer.scale = calibrated_scale
                        print("ELEMENT_PLAYBACK_CURSOR_SCALE|" + json.dumps({
                            "basis": calibrated_scale.basis,
                            "mm_per_point": calibrated_scale.mm_per_point,
                            "limit_cm_per_second": limit,
                        }), flush=True)
                if page not in pending:
                    if attached is not None:
                        attached.detach()
                        attached = None
                    time.sleep(0.1)
                    continue
                if attached is not prepared[page].presenter:
                    if attached is not None:
                        attached.detach()
                    attached = prepared[page].presenter
                    if bridge and (not bridge.buttons or attached.frame):
                        bridge.discover()
                    attached.attach(preview_hwnd, active)
                if page not in streams:
                    if limit is not None:
                        pacers[page] = TracePacer(limit, calibrated_scale, prepared[page].presenter.scale)
                    streams[page] = page_stream(
                        prepared[page],
                        width,
                        height,
                        helpers[page],
                        metrics[page],
                        pacer=pacers.get(page),
                    )
                    print(
                        f"ELEMENT_PLAYBACK_PAGE_BEGIN|{slide.SlideIndex}|{int((time.monotonic()-started)*1000)}",
                        flush=True,
                    )
                frame_started = time.perf_counter()
                try:
                    next(streams[page])
                    render_samples.setdefault(page, []).append(time.perf_counter() - frame_started)
                except StopIteration:
                    attached.detach()
                    attached = None
                    del pending[page]
                    print(
                        f"ELEMENT_PLAYBACK_PAGE_DONE|{slide.SlideIndex}|{int((time.monotonic()-started)*1000)}",
                        flush=True,
                    )
                    # Respect a manual page switch; resume the other page on its next frame.
                    if pending and str(active.View.Slide.SlideID) == page:
                        later = sorted(pending, key=lambda p: slides[p].SlideIndex)
                        next_page = next(
                            (
                                p
                                for p in later
                                if slides[p].SlideIndex > slide.SlideIndex
                            ),
                            later[0],
                        )
                        active.View.GotoSlide(slides[next_page].SlideIndex)
                        slide = slides[next_page]
                        page = next_page
                        last_view_check = 0.0
                remaining = FRAME_DELAY - (time.perf_counter() - frame_started)
                if remaining > 0:
                    time.sleep(remaining)
            # All helpers are already hidden. One cleanup after every page has finished.
            for page, samples in render_samples.items():
                ordered = sorted(samples)
                metrics[page].update(
                    rendered_frames=len(samples),
                    active_render_seconds=round(sum(samples), 3),
                    median_frame_ms=round(ordered[len(ordered) // 2] * 1000, 2),
                    p95_frame_ms=round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))] * 1000, 2),
                )
            for page_helpers in helpers.values():
                for helper in page_helpers:
                    helper.Delete()
                page_helpers.clear()
            deck.Save()
            if content_signature(copy) != expected:
                raise RuntimeError("Preview content or geometry changed during output")
            if sha256(source.read_bytes()).hexdigest() != original_hash:
                raise RuntimeError("Received source changed during output")
            restored = Presentation(copy)
            for page in restored.slides:
                ids = state["targets"].get(str(page.slide_id), [])
                for shape in page.shapes:
                    if shape.shape_id in ids and shape._element[0].find(
                        "{http://schemas.openxmlformats.org/presentationml/2006/main}cNvPr"
                    ).get("hidden") in {"1", "true"}:
                        raise RuntimeError("A preview element remains hidden")
            if stop_file is not None:
                # The caller only acknowledges a finished, foreground-rendered preview.
                proof = {"mode": mode, "source_sha256": original_hash, "pages": metrics}
                manifest.with_suffix(".complete.json").write_text(json.dumps(proof), encoding="utf-8")
            print("ELEMENT_PLAYBACK_SWARM_METRICS|" + json.dumps(metrics), flush=True)
            print("ELEMENT_PLAYBACK_WORKER_FINISHED", flush=True)
            completed = True
            print(f"PATH_PLAYBACK_OK|objects={sum(len(ids) for ids in state['targets'].values())}"
                  f"|seconds={time.monotonic() - started:.3f}|file={copy}|mode={mode}", flush=True)
        finally:
            if bridge:
                bridge.shutdown()
            # Failed previews stay recoverable. Remove all temporary editor objects.
            if deck is not None:
                for page_helpers in helpers.values():
                    for helper in page_helpers:
                        try:
                            helper.Delete()
                        except Exception:
                            pass
                if not completed:
                    try:
                        for slide in deck.Slides:
                            ids = state["targets"].get(str(slide.SlideID), [])
                            for shape in slide.Shapes:
                                if shape.Id in ids:
                                    shape.Visible = -1
                        deck.Save()
                    except Exception:
                        pass
            for presenter in presenters:
                presenter.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
