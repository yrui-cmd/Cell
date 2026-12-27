"""Windows desktop replay for cell_ppt, derived from the SU7 0.4.21 live editor.

The manifest identifies the isolated copy, pages and native shapes. No image
recognition, network access or separate SU7 installation is needed.
"""

import json
import math
import os
import sys
import time
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import NamedTuple

from pptx import Presentation
from pptx.util import Pt

from cursor_overlay import CursorOverlay
from cursor_ribbon import Action, OfficeBridge, Ribbon, catalog
from powerpoint_drawing import Drawing
from swarm_motion import COLORS, FRAMES_PER_SECOND, ease, flight, frame_budget, leaders
from window_recording import matches_preview_title

WORKER_COUNT = len(COLORS)
FRAME_DELAY = 1 / FRAMES_PER_SECOND


class PreparedPage(NamedTuple):
    texts: dict
    graphics: dict
    info: dict
    clones: dict
    frame_ids: set
    presenter: CursorOverlay
    text_steps: dict
    shape_keys: dict
    clone_keys: dict
    connectors: dict
    actions: dict


def cache_text_steps(source, full):
    """Cache character positions while the native text still has its original layout."""
    text = source.TextFrame.TextRange
    steps = []
    for offset, units, char, _ in character_steps(full):
        bounds = text.Characters(offset, units)
        x = float(bounds.BoundLeft) + float(bounds.BoundWidth)
        y = float(bounds.BoundTop) + float(bounds.BoundHeight) * 0.71
        steps.append((char, x, y))
    return steps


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


def fit_preview(window):
    """Set the editor layout once, before any pointers or native edits appear."""
    # Narrow only a wide thumbnail pane. Respect a smaller or collapsed
    # pane, even when playing a previous copy again.
    try:
        if window.SplitHorizontal > 8:
            window.SplitHorizontal = 8
            time.sleep(0.12)
    except Exception:
        # Some Office layouts do not expose a resizable thumbnail pane.
        pass
    window.View.ZoomToFit = True
    fitted_zoom = window.View.Zoom
    window.View.ZoomToFit = False
    # Leave a small margin for real selection handles on all four sides.
    window.View.Zoom = max(10, round(fitted_zoom * 0.96))


def configure_preview_window(app, window):
    """Keep the thumbnail pane, the Home ribbon and the editable page visible."""
    window.Activate()
    app.WindowState = 3
    window.WindowState = 3
    # Normal editor view exposes both the native ribbon and the slide pane.
    for control in ("HideRibbon", "MinimizeRibbon"):
        try:
            if app.CommandBars.GetPressedMso(control):
                app.CommandBars.ExecuteMso(control)
                time.sleep(0.18)
        except Exception:
            # Older Office versions may omit one of these controls.
            pass
    window.ViewType = 9
    app.WindowState = 3
    window.WindowState = 3
    time.sleep(0.24)
    try:
        window.Panes.Item(2).Activate()
    except Exception:
        pass
    fit_preview(window)
    time.sleep(0.20)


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
    geometry = shape._element.find(
        "{http://schemas.openxmlformats.org/presentationml/2006/main}spPr"
    )
    if geometry is None:
        return False
    drawing = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    if int(shape.shape_type) == 17:
        fill = any(
            geometry.find(drawing + kind) is not None
            for kind in ("solidFill", "gradFill", "pattFill", "blipFill")
        )
        line = geometry.find(drawing + "ln")
        return fill or (line is not None and line.find(drawing + "noFill") is None)
    preset = geometry.find(drawing + "prstGeom")
    if preset is not None and "rect" in preset.get("prst", "").lower():
        return True
    if (
        shape.has_text_frame
        and shape.text.strip()
        and getattr(getattr(shape, "fill", None), "type", None) is not None
    ):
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
    if not all_points:
        return False
    extent_x = max(int(point.get("x")) for point in all_points) - min(
        int(point.get("x")) for point in all_points
    )
    extent_y = max(int(point.get("y")) for point in all_points) - min(
        int(point.get("y")) for point in all_points
    )
    for command in commands:
        points = command.findall(drawing + "pt")
        if not points:
            continue
        coordinates = [tuple(int(point.get(key)) for key in ("x", "y")) for point in points]
        point = coordinates[-1]
        if command.tag in {drawing + "lnTo", drawing + "cubicBezTo"} and previous is not None:
            horizontal |= (
                all(abs(value[1] - previous[1]) <= extent_y * 0.015 for value in coordinates)
                and abs(point[0] - previous[0]) >= extent_x * 0.05
            )
            vertical |= (
                all(abs(value[0] - previous[0]) <= extent_x * 0.015 for value in coordinates)
                and abs(point[1] - previous[1]) >= extent_y * 0.05
            )
        previous = point
    return horizontal and vertical


BUSY_ERRORS = {-2147418111, -2147417846}


def com_retry(action, timeout=8.0):
    """Retry only explicit RPC busy/rejected calls; other failures stay visible."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return action()
        except Exception as error:
            if getattr(error, "hresult", None) not in BUSY_ERRORS or time.monotonic() >= deadline:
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


def slide_plan(presentation, targets):
    """Match the manifest's visible shapes without changing slide reading order."""
    frames, connectors = {}, {}
    for slide in presentation.slides:
        page = str(slide.slide_id)
        ids = set(targets.get(page, ()))
        frames[page], connectors[page] = set(), {}
        for shape in slide.shapes:
            sid = shape.shape_id
            if sid not in ids:
                continue
            if shape.shape_type == 9:
                preset = shape._element.find("{*}spPr/{*}prstGeom")
                if (
                    preset is not None
                    and preset.get("prst") in ("line", "straightConnector1")
                    and not shape.rotation
                ):
                    # python-pptx resolves both flip flags in the endpoint properties.
                    connectors[page][sid] = (
                        (shape.begin_x / Pt(1), shape.begin_y / Pt(1)),
                        (shape.end_x / Pt(1), shape.end_y / Pt(1)),
                    )
                continue
            if shape.width is None or shape.height is None:
                continue
            if shape.width >= Pt(12) and shape.height >= Pt(3) and is_frame_shape(shape):
                frames[page].add(sid)
    return frames, connectors


def prepare_page(slide, shapes, W, H, helpers, frame_ids, connectors, actions):
    """Create native text helpers before displaying the first page."""
    texts, graphics, info, clones, text_steps = {}, {}, {}, {}, {}
    editor = Drawing(slide, helpers)
    for ordinal, shape in enumerate(shapes, 1):
        sid = shape.Id
        x, y, w, h = map(float, (shape.Left, shape.Top, shape.Width, shape.Height))
        text = (
            shape.TextFrame.TextRange.Text if shape.HasTextFrame and shape.TextFrame.HasText else ""
        )
        info[sid] = (x, y, w, h, ordinal, text)
        if text.strip():
            texts[sid] = shape
            clone = shape.Duplicate().Item(1)
            helpers.append(clone)
            clone.Visible = 0
            clone.Left, clone.Top = x, y
            clones[sid] = clone
            text_steps[sid] = cache_text_steps(shape, text)
            editor.prepare_text(sid, shape, clone)
        if not text.strip() or sid in frame_ids:
            graphics[sid] = shape
    # PowerPoint recalculates its viewport the first time an overhanging
    # title has a non-empty line. Reserve its real text bounds, without
    # visible ink, before fitting the editor. A blank rectangle cannot
    # reserve line metrics. Remove the helper with the other drafts.
    for sid, source in texts.items():
        x, y, w, h = info[sid][:4]
        if x >= 0 and y >= 0 and x + w <= W and y + h <= H:
            continue
        marker = source.Duplicate().Item(1)
        helpers.append(marker)
        marker.Name = "PPT_EditorBounds"
        marker.Left, marker.Top = x, y
        marker.Line.Visible = 0
        marker.Fill.Visible = 0
        marker.Shadow.Visible = 0
        marker.TextFrame2.TextRange.Font.Fill.Transparency = 1.0
        marker.Visible = -1
    presenter = CursorOverlay(slide, W, H, COLORS)
    presenter.editor = editor
    shapes = {**graphics, **texts}
    # ZOrderPosition can include members of nested groups. Shapes.Range needs
    # the top-level collection indices, including the temporary text clones.
    positions = {item.Id: n for n, item in enumerate(slide.Shapes, 1)}
    shape_keys = {sid: positions[sid] for sid in shapes}
    clone_keys = {sid: positions[clone.Id] for sid, clone in clones.items()}
    presenter.native_by_key = {positions[s.Id]: s for s in (*shapes.values(), *clones.values())}
    return PreparedPage(
        texts,
        graphics,
        info,
        clones,
        frame_ids,
        presenter,
        text_steps,
        shape_keys,
        clone_keys,
        connectors,
        actions,
    )


def page_stream(prepared, W, H, helpers, metrics):
    texts, graphics, info = prepared.texts, prepared.graphics, prepared.info
    clones, frame_ids = prepared.clones, prepared.frame_ids
    cues = prepared.presenter
    editor, ribbon, pointers = cues.editor, cues.ribbon, cues.pointers
    graphic_ids = sorted(graphics, key=lambda sid: info[sid][4])
    ordered_ids = sorted(info, key=lambda sid: info[sid][4])
    path_parts = split_path_sequence(ordered_ids)
    cues.style(leaders(path_parts, set(texts)))
    travel_steps, drag_steps = frame_budget(len(ordered_ids))
    connectors, actions = prepared.connectors, prepared.actions
    unit = min(W, H) / 540
    small_slide = len(ordered_ids) <= 72
    # A table or an image gives a more informative first tool than a
    # page-sized backdrop. Do not make the remaining workers wait for it.
    starters = [part[0] for part in path_parts if part and part[0] in graphics]
    preferred = next(
        (
            sid
            for kind in ("table", "image")
            for sid in starters
            if sid in actions and actions[sid][0].tool == kind
        ),
        None,
    )
    if preferred is None:
        preferred = next(
            (sid for sid in starters if info[sid][2] * info[sid][3] < W * H * 0.86), None
        )
    departures = set()
    tick = 0

    def click(i):
        cues.click(i)

    def move_to(i, target, steps, *, menu=False):
        # Native geometry always owns the tip at touchdown. Only free travel bows.
        pointer = pointers[i]
        start = (float(pointer.Left), float(pointer.Top))
        head = cues.headroom / cues.scale
        left = cues.leftroom / cues.scale
        right = cues.rightroom / cues.scale
        point = (
            max(-left if menu else 0.0, min(W + (right if menu else 0.0), target[0])),
            max(-head if menu else 0.0, min(H, target[1])),
        )
        pointer.Visible = -1
        opening = i in departures
        departures.discard(i)
        if opening:
            steps = max(steps, 27 + (i * 5) % 10)
        distance = math.dist(start, point)
        if distance > 0.12 * max(W, H):
            steps = max(steps, 6)
        start_above = (start[0] + left, start[1] + head)
        end_above = (point[0] + left, point[1] + head)

        def at(t):
            if menu and ribbon.stage == "hover":
                q = ease(t)
                dx, dy = point[0] - start[0], point[1] - start[1]
                # Sweep through the list, keeping the tip inside the dropdown.
                return (
                    start[0] + dx * q + min(12 / cues.scale, abs(dy) * 0.09) * 4 * q * (1 - q),
                    start[1] + dy * q,
                )
            x, y = flight(start_above, end_above, i, t, W + left + right, H + head, opening=opening)
            return x - left, y - head

        samples = min(10, max(1, math.ceil(distance * cues.scale / (steps * 17))))
        for n in range(1, steps + 1):
            if samples > 1:
                cues.routes[i] = [at((n - 1 + k / samples) / steps) for k in range(1, samples)]
            pointer.Left, pointer.Top = at(n / steps) if n < steps else point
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
            action = Action("text")
        elif sid in connectors:
            action = Action("line", 1)
        elif sid in frame_ids:
            action = Action("image", 0)
        else:
            action = Action("shape", ("path", ""))
        if not ribbon.reserve(i, action, tick):
            return False
        try:
            if text:
                if not editor.select(clones[sid]):
                    return False
            elif ribbon.tool in ("fill", "outline"):
                x, y = info[sid][:2]
                obj = editor.begin(sid, graphics[sid], x, y, sid in clones)
                if not editor.select(obj):
                    return False
            yield from move_to(i, cues.screen_point(ribbon.button()), 23, menu=True)
            destination = ribbon.open()
            if not destination:
                return True
            cues.surface.track_popup(ribbon.bridge.popup)
            click(i)
            visits = metrics.setdefault("menu_actions", {})
            visits[ribbon.tool] = visits.get(ribbon.tool, 0) + 1
            for _ in range(5):
                yield
            if not ribbon.bridge.popup:
                return True
            ribbon.stage = "hover"
            yield from move_to(i, cues.screen_point(destination), 19, menu=True)
            # Apply only exact values on the verified scratch object.
            if ribbon.target_size or ribbon.target_white is not None:
                if ribbon.apply_exact(editor.owns_selection()):
                    click(i)
            for _ in range(10):
                yield
            return True
        finally:
            ribbon.close(tick)
            if cues.surface:
                cues.surface.track_popup(None)
            editor.unselect()

    def launch():
        active = [i for i, part in enumerate(path_parts) if part]
        if not active:
            return
        cues.arriving = True
        departures.update(active)
        for i in active:
            ptr = pointers[i]
            ptr.Left, ptr.Top = W * 0.50, H * 0.51
            ptr.Visible = -1
        metrics.update(launch_workers=len(active), lead_workers=len(cues.badges))
        cues.publish()
        yield

    def show_shape(sid, visible=True, clone=False):
        keys = prepared.clone_keys if clone else prepared.shape_keys
        cues.show(keys[sid], visible)

    metrics.update(
        partition_count=WORKER_COUNT,
        partition_sizes=[len(part) for part in path_parts],
        max_active_workers=0,
    )
    drawn, active_kind = set(), {}
    parallel_text_frames = parallel_frames = 0

    def reveal_graphic(sid):
        # A text-bearing frame keeps its hidden-text clone until typing ends.
        show_shape(sid, clone=sid in clones)
        drawn.add(sid)

    def draw_connector(i, sid, steps_to_start):
        pointer = pointers[i]
        origin, end = connectors[sid]
        yield from move_to(i, origin, steps_to_start)
        click(i)
        editor.begin(sid, graphics[sid], *origin)
        steps = max(5, drag_steps)
        for n in range(1, steps + 1):
            amount = ease(n / steps)
            point = tuple(a + (b - a) * amount for a, b in zip(origin, end))
            pointer.Left, pointer.Top = point
            editor.extend_line(sid, origin, point)
            yield
        click(i)
        metrics["drawn_connectors"] = metrics.get("drawn_connectors", 0) + 1

    def draw_graphic(i, sid):
        pointer = pointers[i]
        active_kind[i] = "graphic"
        x, y, sw, sh, *_ = info[sid]
        visit = yield from choose_tool(i, sid)
        travel = max(travel_steps, 27) if visit else travel_steps
        if sid in connectors:
            yield from draw_connector(i, sid, travel)
        elif sid in frame_ids:
            yield from move_to(i, (x, y), travel)
            click(i)
            left, top = max(0, x), max(0, y)
            width = max(1, min(W, x + sw) - left)
            height = max(1, min(H, y + sh) - top)
            editor.begin(sid, graphics[sid], left, top, sid in clones)
            stride = 3 if len(ordered_ids) > 72 else 1
            for frame in range(1, drag_steps + 1):
                progress = ease(frame / drag_steps)
                current_w, current_h = max(1, width * progress), max(1, height * progress)
                if frame == drag_steps or (frame + i) % stride == 0:
                    editor.grow(sid, current_w, current_h)
                pointer.Left, pointer.Top = min(W, left + current_w), min(H, top + current_h)
                metrics["graphic_drag_frames"] = metrics.get("graphic_drag_frames", 0) + 1
                yield
            click(i)
            metrics["dragged_graphics"] = metrics.get("dragged_graphics", 0) + 1
        else:
            yield from move_to(i, (x + sw / 2, y + sh / 2), travel)
            click(i)
        editor.finish(sid)
        reveal_graphic(sid)
        yield
        if small_slide:
            for _ in range(5):
                yield
        active_kind.pop(i, None)

    def type_text(i, sid):
        c = pointers[i]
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
        if i in departures and any(k not in drawn for k in parents):
            # An early text worker can approach its label while the frame
            # expands. It still cannot reveal a letter before its parent.
            active_kind[i] = "waiting"
            yield from move_to(i, (x + sw * 0.12, y + sh * 0.42), 30)
        while any(k not in drawn for k in parents):
            active_kind[i] = "waiting"
            c.Visible = 0
            yield
        active_kind[i] = "text"
        steps = prepared.text_steps[sid]
        if steps:
            _, x, y = steps[0]
        start = max(0, min(W, x)), max(0, min(H, y))
        visit = yield from choose_tool(i, sid, text=True)
        yield from move_to(i, start, max(travel_steps, 27) if visit else travel_steps)
        click(i)
        show_shape(sid, clone=True)
        for ch, x, y in steps:
            cx, cy = max(0, min(W, x)), max(0, min(H, y))
            is_han = "\u4e00" <= ch <= "\u9fff"
            if cx < c.Left - 20 * unit or abs(cy - c.Top) > 14 * unit:
                visit = yield from choose_tool(i, sid, text=True)
                yield from move_to(i, (cx, cy), 27 if visit else min(18, travel_steps))
                click(i)
            elif not small_slide:
                c.Left, c.Top = cx, cy
            if small_slide and ch.strip():
                start_x, start_y = c.Left, c.Top
                ticks = 3 if is_han else 2
                for tick in range(1, ticks + 1):
                    c.Left = start_x + (cx - start_x) * tick / ticks
                    c.Top = start_y + (cy - start_y) * tick / ticks
                    yield
            elif is_han:
                yield
            c.Left, c.Top = cx, cy
            editor.append(sid, ch)
            yield
        editor.verify_text(sid, full)
        show_shape(sid)
        show_shape(sid, visible=False, clone=True)
        active_kind.pop(i, None)

    def path_worker(i, part):
        if not part:
            return
        pointers[i].Visible = -1
        yield
        for sid in part:
            if sid in graphics:
                yield from draw_graphic(i, sid)
            if sid in texts:
                yield from type_text(i, sid)
        pointers[i].Visible = 0

    yield from launch()
    agents = [path_worker(index, part) for index, part in enumerate(path_parts)]
    while agents:
        tick += 1
        if tick > 20:
            cues.arriving = False
        agents = advance(agents)
        active_workers = sum(value != "waiting" for value in active_kind.values())
        metrics["max_active_workers"] = max(metrics["max_active_workers"], active_workers)
        if active_workers > 1:
            parallel_frames += 1
        if sum(v == "text" for v in active_kind.values()) > 1:
            parallel_text_frames += 1
        cues.publish()
        yield
    metrics.update(
        click_cues=cues.pulse_count,
        overlay_frames=cues.frame,
        fixed_view=True,
        menu_visits=ribbon.visits if ribbon else 0,
        native_size_selections=ribbon.selections if ribbon else 0,
        native_fill_selections=ribbon.colors if ribbon else 0,
    )
    metrics.update(editor.report())
    # Hide only here. Delete in one final cleanup, never during typing.
    for helper in helpers:
        helper.Visible = 0

    metrics.update(parallel_frames=parallel_frames, parallel_text_frames=parallel_text_frames)


def run(manifest):
    import win32com.client, win32gui

    # Fail before opening PowerPoint if the optional platform dependency is missing.
    from importlib.util import find_spec

    if find_spec("pypinyin") is None:
        raise ImportError("Install pypinyin before starting playback")

    manifest = Path(manifest).resolve()
    state = json.loads(manifest.read_text(encoding="utf-8-sig"))
    from transfer import write

    copy, source = Path(state["copy"]).resolve(), Path(state["source"]).resolve()
    if (
        copy.parent != manifest.parent
        or copy == source
        or sha256(copy.read_bytes()).hexdigest() != state["copy_sha256"]
    ):
        raise ValueError("Invalid isolated preview copy")
    original_hash = sha256(source.read_bytes()).hexdigest()
    expected = content_signature(copy)
    if state.get("source_sha256", original_hash) != original_hash:
        raise ValueError("The playback source changed before opening")
    presentation = Presentation(copy)
    frames, connectors = slide_plan(presentation, state["targets"])
    actions = catalog(presentation)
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
            width, height = float(deck.PageSetup.SlideWidth), float(deck.PageSetup.SlideHeight)
            prepared = {}
            for page in pending:
                helpers[page] = []
                metrics[page] = {}
                prepared[page] = prepare_page(
                    slides[page],
                    pending[page],
                    width,
                    height,
                    helpers[page],
                    frames[page],
                    connectors[page],
                    actions[page],
                )
                presenters.append(prepared[page].presenter)
            window = deck.NewWindow()
            configure_preview_window(app, window)
            if pending:
                window.View.GotoSlide(min(slides[k].SlideIndex for k in pending))
            import win32process

            preview_windows = []
            win32gui.EnumWindows(
                lambda hwnd, _: (
                    preview_windows.append(hwnd)
                    if matches_preview_title(win32gui.GetWindowText(hwnd), copy)
                    else None
                ),
                None,
            )
            if len(preview_windows) != 1:
                raise RuntimeError("Cannot uniquely identify the PowerPoint preview window")
            preview_hwnd = preview_windows[0]
            binding = {
                "job_id": state["job_id"],
                "run_id": state["run_id"],
                "hwnd": preview_hwnd,
                "pid": win32process.GetWindowThreadProcessId(preview_hwnd)[1],
                "player_pid": os.getpid(),
            }
            write(manifest.parent / "window-ready.json", binding)
            if state.get("recording_gate"):
                from recording_layers import publish_layers

                last_layers = None
            request_preview_foreground(window, win32gui, preview_hwnd)
            bridge = OfficeBridge(preview_hwnd)
            for presenter in presenters:
                presenter.editor.window = window
                presenter.ribbon = Ribbon(bridge)
            # An inactive window can remain behind another app for minutes.
            # Start the recording handshake only when our editor is visible.
            if state.get("recording_gate") and not preview_has_focus(win32gui, preview_hwnd):
                print("ELEMENT_PLAYBACK_WAITING_FOR_FOREGROUND", flush=True)
                deadline = time.monotonic() + 900
                while not preview_has_focus(win32gui, preview_hwnd):
                    if (manifest.parent / "playback.cancel").exists():
                        raise RuntimeError("Playback cancelled before recording")
                    if time.monotonic() >= deadline:
                        raise RuntimeError("PowerPoint did not receive focus")
                    time.sleep(0.1)
                print("ELEMENT_PLAYBACK_FOREGROUND_READY", flush=True)
            if preview_has_focus(win32gui, preview_hwnd):
                bridge.discover()
            print("ELEMENT_PLAYBACK_EDITOR_OPEN", flush=True)
            if state.get("recording_gate"):
                wait_for_start(
                    manifest.parent / "recording.started", manifest.parent / "playback.cancel"
                )
            streams = {}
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
                if (manifest.parent / "playback.cancel").exists():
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
                    streams[page] = page_stream(
                        prepared[page],
                        width,
                        height,
                        helpers[page],
                        metrics[page],
                    )
                    print(
                        f"ELEMENT_PLAYBACK_PAGE_BEGIN|{slide.SlideIndex}|{int((time.monotonic()-started)*1000)}",
                        flush=True,
                    )
                frame_started = time.perf_counter()
                try:
                    next(streams[page])
                    if state.get("recording_gate"):
                        last_layers = publish_layers(
                            manifest.parent, binding, attached.surface, last_layers
                        )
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
                            (p for p in later if slides[p].SlideIndex > slide.SlideIndex),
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
                    p95_frame_ms=round(
                        ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))] * 1000, 2
                    ),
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
            print("ELEMENT_PLAYBACK_SWARM_METRICS|" + json.dumps(metrics), flush=True)
            print("ELEMENT_PLAYBACK_WORKER_FINISHED", flush=True)
            completed = True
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
    raise SystemExit(run(sys.argv[1]))
