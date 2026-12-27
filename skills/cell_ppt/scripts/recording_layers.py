"""Record only the native menu and live pointer windows of this PowerPoint replay."""

import json
import threading
import time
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
    """Own one WGC session without ever making the video writer wait for Office."""

    FIRST_FRAME_TIMEOUT = 0.95

    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.latest = None
        self.closed = threading.Event()
        self.started = time.monotonic()
        self.worker = threading.Thread(target=self._capture, daemon=True)
        self.worker.start()

    def _capture(self):
        from windows_capture import WindowsCapture

        try:
            if self.closed.is_set():
                return
            capture = WindowsCapture(
                window_hwnd=self.hwnd,
                cursor_capture=False,
                draw_border=False,
                secondary_window=False,
                minimum_update_interval=50,
            )

            @capture.event
            def on_frame_arrived(frame, control):
                if self.closed.is_set():
                    control.stop()
                    return
                # WGC owns the buffer until this callback returns.
                image = frame.frame_buffer.copy()
                if not self.closed.is_set():
                    self.latest = image

            @capture.event
            def on_closed():
                self.close()

            if self.closed.is_set():
                return
            handle = capture.start_free_threaded()
            while not self.closed.wait(0.2):
                if handle.is_finished():
                    return
            # A disappearing popup usually stops itself. A forced stop can block
            # on its final callback, so even this fallback stays on the worker.
            for _ in range(12):
                if handle.is_finished():
                    return
                time.sleep(0.012)
            if not handle.is_finished():
                handle.stop()
        except (RuntimeError, OSError):
            # Office may destroy the window during either startup or shutdown.
            pass
        except Exception as error:
            # windows-capture 2.x raises a plain Exception when a closing HWND
            # cannot become a GraphicsCaptureItem. Revalidate on the next frame.
            if "GraphicsCaptureItem" not in str(error):
                raise
        finally:
            self.close()

    def expired(self):
        return self.closed.is_set() or (
            self.latest is None and time.monotonic() - self.started > self.FIRST_FRAME_TIMEOUT
        )

    def close(self):
        self.closed.set()
        self.latest = None


class RecordingLayers:
    # Leave room for overlapping menu transitions, but bound stalled sessions
    # independently so a misbehaving menu cannot starve the pointer window.
    MAX_RETIRING_PER_ROLE = 4
    SHUTDOWN_TIMEOUT = 1.5

    def __init__(self, directory, binding):
        import win32gui
        import win32process

        self.path = Path(directory) / "recording-layers.json"
        self.gui, self.process = win32gui, win32process
        self.binding = binding
        self.active = {}
        self.frames = {"menu": 0, "cursor": 0}
        self.retiring = {role: [] for role in self.frames}
        self.menu_opened = False

    def _retire(self, role):
        layer = self.active.pop(role)
        layer.close()
        self.retiring[role].append(layer)

    def render(self, base, view, bounds):
        try:
            info = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            info = {}
        wanted = bound_layers(self.binding, info, self.gui, self.process)
        if "menu" in wanted:
            self.menu_opened = True
        for role, layer in list(self.active.items()):
            if layer.hwnd != wanted.get(role) or layer.expired():
                self._retire(role)
        for pending in self.retiring.values():
            pending[:] = [layer for layer in pending if layer.worker.is_alive()]
        result = base
        for role, hwnd in wanted.items():  # Office dropdown, then the click-through cursor window
            try:
                if role not in self.active:
                    if len(self.retiring[role]) >= self.MAX_RETIRING_PER_ROLE:
                        continue
                    self.active[role] = _Layer(hwnd)
                image = self.active[role].latest
                if image is None:
                    continue
                rect = self.gui.GetWindowRect(hwnd)
            except (self.gui.error, RuntimeError):
                # These windows can disappear between validation and capture.
                if role in self.active:
                    self._retire(role)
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
        for role in list(self.active):
            self._retire(role)
        deadline = time.monotonic() + self.SHUTDOWN_TIMEOUT
        for pending in self.retiring.values():
            for layer in pending:
                layer.worker.join(timeout=max(0, deadline - time.monotonic()))
            pending.clear()
