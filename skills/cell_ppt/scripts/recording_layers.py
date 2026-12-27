"""Record only the native menu and live pointer windows of this PowerPoint replay."""

import json
from pathlib import Path


def publish_layers(root, binding, surface, previous):
    """The player is the only authority on which Office popup it opened."""
    current = (surface.hwnd, surface.popup or 0)
    if current != previous:
        from transfer import write

        try:
            write(root / "recording-layers.json", dict(binding, cursor=current[0], menu=current[1]))
        except PermissionError:
            # A reader on Windows may briefly prevent atomic replacement.
            return previous
    return current


def bound_layers(binding, info, gui, process):
    """Fail closed on an old run, an unrelated window, or a closing popup."""
    if not isinstance(info, dict) or any(
        info.get(key) != binding[key] for key in ("run_id", "job_id", "hwnd", "pid", "player_pid")
    ):
        return {}
    root = binding["hwnd"]
    foreground = gui.GetForegroundWindow()
    layers = {}
    for role in ("menu", "cursor"):
        hwnd = info.get(role)
        if type(hwnd) is not int or hwnd <= 0:
            continue
        try:
            if not gui.IsWindowVisible(hwnd) or gui.GetWindow(hwnd, 4) != root:  # GW_OWNER
                continue
            pid = process.GetWindowThreadProcessId(hwnd)[1]
            cls = gui.GetClassName(hwnd)
            if role == "menu":
                if foreground == hwnd and pid == binding["pid"] and cls == "Net UI Tool Window":
                    layers[role] = hwnd
            elif (
                pid == binding["player_pid"]
                and cls.lower() == "static"
                and gui.GetWindowText(hwnd) == "Cell PPT Native Cursors"
                and foreground in (root, layers.get("menu"))
            ):
                layers[role] = hwnd
        except (gui.error, OverflowError):
            continue
    return layers


def frame_bounds(rect, width, height):
    """WGC can omit the invisible resize margins of a maximized editor."""
    x0, y0, x1, y1 = rect
    return (x0 + (x1 - x0 - width) // 2, y0 + (y1 - y0 - height) // 2, width, height)


def composite(frame, view, root_bounds, overlay, rect):
    """Place premultiplied BGRA window pixels over BGR, clipped to the editor."""
    import cv2

    left, top, width, height = root_bounds
    x, y, w, h = view
    oh, ow = overlay.shape[:2]
    ox, oy, _, _ = frame_bounds(rect, ow, oh)
    dx = x + round((ox - left) * w / width)
    dy = y + round((oy - top) * h / height)
    sw, sh = max(1, round(ow * w / width)), max(1, round(oh * h / height))
    x0, y0, x1, y1 = max(x, dx), max(y, dy), min(x + w, dx + sw), min(y + h, dy + sh)
    if x1 <= x0 or y1 <= y0:
        return False
    scaled = cv2.resize(overlay, (sw, sh))[y0 - dy : y1 - dy, x0 - dx : x1 - dx]
    dst = frame[y0:y1, x0:x1]
    alpha = cv2.extractChannel(scaled, 3)
    if not cv2.countNonZero(alpha):
        return False
    remaining = cv2.cvtColor(cv2.bitwise_not(alpha), cv2.COLOR_GRAY2BGR)
    cv2.multiply(dst, remaining, dst=dst, scale=1 / 255)
    cv2.add(dst, cv2.cvtColor(scaled, cv2.COLOR_BGRA2BGR), dst=dst)
    return True


class _Layer:
    def __init__(self, hwnd, capture):
        self.hwnd = hwnd
        self.latest = None
        self.capture = capture

        @capture.event
        def on_frame_arrived(frame, control):
            # The WGC callback buffer is valid only until the callback returns.
            self.latest = frame.frame_buffer.copy()

        @capture.event
        def on_closed():
            self.latest = None

        self.control = capture.start_free_threaded()

    def close(self):
        try:
            self.control.stop()
        except RuntimeError:
            # Office may already have destroyed this exact dropdown.
            pass
        self.latest = None


class RecordingLayers:
    def __init__(self, directory, binding):
        import win32gui
        import win32process

        self.path = Path(directory) / "recording-layers.json"
        self.gui, self.process = win32gui, win32process
        self.binding = binding
        self.active = {}
        self.frames = {"menu": 0, "cursor": 0}
        self.menu_opened = False

    def render(self, base, view, bounds):
        from windows_capture import WindowsCapture

        try:
            info = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            info = {}
        wanted = bound_layers(self.binding, info, self.gui, self.process)
        if "menu" in wanted:
            self.menu_opened = True
        for role, layer in list(self.active.items()):
            if layer.hwnd != wanted.get(role):
                self.active.pop(role).close()
        result = base
        for role, hwnd in wanted.items():  # Office dropdown, then the click-through cursor window
            try:
                if role not in self.active:
                    capture = WindowsCapture(
                        window_hwnd=hwnd,
                        cursor_capture=False,
                        draw_border=False,
                        secondary_window=False,
                        minimum_update_interval=50,
                    )
                    self.active[role] = _Layer(hwnd, capture)
                image = self.active[role].latest
                if image is None:
                    continue
                rect = self.gui.GetWindowRect(hwnd)
            except (self.gui.error, RuntimeError):
                # These windows can disappear between validation and capture.
                if role in self.active:
                    self.active.pop(role).close()
                continue
            if result is base:
                result = base.copy()
            if composite(result, view, bounds, image, rect):
                self.frames[role] += 1
        return result

    def verify(self, has_targets):
        if has_targets and not self.frames["cursor"]:
            raise RuntimeError("No live pointer frames were captured")
        if self.menu_opened and not self.frames["menu"]:
            raise RuntimeError("No opened Office dropdown was captured")

    def close(self):
        for layer in self.active.values():
            layer.close()
        self.active.clear()
