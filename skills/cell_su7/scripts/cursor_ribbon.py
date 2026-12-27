"""Read and operate Office's real ribbon on the isolated PowerPoint window.

This module draws no UI. If Office cannot expose a control, skip that trip.
"""
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import threading
import time
from typing import NamedTuple


class Action(NamedTuple):
    tool: str
    value: object = None


def _fill_value(node, *, nested=False):
    if node is None:
        return None
    prefix = './/' if nested else ''
    ramp = node.find(prefix + '{*}gradFill/{*}gsLst')
    stops = ramp.findall('{*}gs/{*}srgbClr') if ramp is not None else ()
    if not stops:
        solid = node.find(prefix + '{*}solidFill/{*}srgbClr')
        stops = [solid] if solid is not None else []
    colors = [stop.get('val', '').upper() for stop in stops]
    colors = [c for c in colors if len(c)==6 and all(k in '0123456789ABCDEF' for k in c)]
    if len(colors) > 1 and colors[0] != colors[-1]:
        return (colors[0], colors[-1])
    return colors[0] if colors else None


def describe(shape):
    """Use read-only XML. Keep font sizes, fills and table dimensions literal."""
    xml = shape._element
    try:
        kind = int(shape.shape_type or 0)
    except (TypeError, ValueError, NotImplementedError):
        # A missing preview hint must not prevent a native object from playing.
        kind = 0
    if kind == 19:
        table = xml.find('.//{*}tbl')
        if table is not None:
            return Action('table', (max(1,len(table.findall('{*}tr'))),
                                     max(1,len(table.findall('{*}tblGrid/{*}gridCol')))))
    if kind in (11, 13, 28, 29):
        return Action('image', 0 if kind in (11, 13) else 1)
    if kind == 6:
        return Action('arrange', _fill_value(xml, nested=True))
    if kind == 3:
        return Action('image', 2)
    geometry = xml.find('{*}spPr/{*}prstGeom')
    preset = geometry.get('prst', '') if geometry is not None else ''
    if kind == 9:
        line = xml.find('{*}spPr/{*}ln')
        arrow = line is not None and any(
            e.get('type', 'none') != 'none' for e in line
            if e.tag.rsplit('}', 1)[-1] in ('headEnd', 'tailEnd'))
        return Action('line', 2 if preset.startswith('bent') else
                      3 if preset.startswith('curved') else int(arrow))
    color = _fill_value(xml.find('{*}spPr'))
    name = {'rect': 'rect', 'ellipse': 'oval', 'triangle': 'triangle',
            'diamond': 'diamond', 'roundRect': 'round', 'hexagon': 'hex',
            'rightArrow': 'arrow', 'star5': 'star'}.get(preset, 'path')
    return Action('shape', (name, color))


def text_action(shape):
    body = shape._element.find('{*}txBody')
    if body is not None:
        for node in body.iter():
            if node.tag.rsplit('}', 1)[-1] in ('rPr', 'defRPr') and node.get('sz'):
                size = node.get('sz', '')
                if size.isdigit() and 100 <= int(size) <= 400000:
                    return Action('text', int(size)/100)
    return Action('text')


def catalog(deck):
    return {str(s.slide_id): {sh.shape_id: (describe(sh), text_action(sh))
            for sh in s.shapes} for s in deck.slides}


class OfficeBridge:
    """One Windows UI Automation connection per live, identified PPT frame."""
    def __init__(self, hwnd):
        import win32process
        self.hwnd = hwnd
        self.pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        self.proc = None
        self.queue = Queue()
        self.buttons = {}
        self.popup = None
        self.faults = 0

    @staticmethod
    def _receive(output, queue):
        try:
            for line in output:
                queue.put(json.loads(line))
        except (ValueError, OSError):
            pass
        finally:
            queue.put(None)

    def _launch(self):
        if self.proc:
            return
        exe = Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
        worker = Path(__file__).with_name('powerpoint_controls.ps1')
        self.proc = subprocess.Popen([
            str(exe), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
            '-File', str(worker), '-Editor', str(self.hwnd), '-OfficeProcess', str(self.pid)
        ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW, text=True, encoding='utf-8')
        threading.Thread(target=self._receive, args=(self.proc.stdout,self.queue), daemon=True).start()

    def call(self, command):
        if self.faults >= 2 and command != 'close':
            return {}
        try:
            self._launch()
            self.proc.stdin.write(command+'\n')
            self.proc.stdin.flush()
            import win32gui
            # Opening a genuine Office popup synchronously notifies the
            # owned surface. The editor cannot finish until we service it.
            deadline = time.monotonic() + (7 if command=='discover' else 3)
            while True:
                win32gui.PumpWaitingMessages()
                try:
                    answer = self.queue.get(timeout=.007)
                    break
                except Empty:
                    if time.monotonic() >= deadline:
                        raise
            if not isinstance(answer, dict):
                raise RuntimeError('PowerPoint controls unavailable')
            if 'error' in answer:
                return {}
            return answer
        except (OSError, Empty, RuntimeError, ValueError):
            # Never consume a late response as another command's answer.
            self.faults += 1
            if command.startswith('open '):
                self._recover_popup()
            self.shutdown()
            self.queue = Queue()
            return {}

    def _recover_popup(self):
        import win32gui as gui
        self.popup = gui.GetForegroundWindow()
        if not self.focused():
            self.popup = None

    def discover(self):
        self.buttons = self.call('discover').get('buttons', {})
        return self.buttons

    def open(self, tool):
        if tool not in self.buttons or self.popup:
            return {}
        response = self.call('open '+tool)
        self.popup = response.get('handle')
        return response

    def focused(self):
        if not self.popup:
            return False
        import win32gui as gui, win32process
        try:
            return (gui.GetForegroundWindow() == self.popup and gui.IsWindowVisible(self.popup)
                    and gui.GetClassName(self.popup) == 'Net UI Tool Window'
                    and gui.GetWindow(self.popup, 4) == self.hwnd
                    and win32process.GetWindowThreadProcessId(self.popup)[1] == self.pid)
        except gui.error:
            return False

    def dismiss(self):
        if self.popup and self.proc:
            self.call('close')
        self.popup = None

    def shutdown(self):
        proc, self.proc = self.proc, None
        if proc is not None:
            try:
                proc.stdin.write('quit\n')
                proc.stdin.close()
                import win32gui
                until = time.monotonic() + 1
                while proc.poll() is None and time.monotonic() < until:
                    win32gui.PumpWaitingMessages()
                    time.sleep(.008)
                proc.wait(timeout=.1)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=3)
            finally:
                proc.stdout.close()
        if self.focused():
            import win32gui as gui, win32con
            gui.PostMessage(self.popup, win32con.WM_CANCELMODE, 0, 0)
        self.popup = None
        self.buttons = {}


# Only match a real item that Office reported for this particular popup.
PRESETS = {
    'rect': ('矩形', 'rectangle', '矩形圖案'),
    'oval': ('椭圆', '橢圓', 'oval'),
    'round': ('矩形: 圆角', 'rounded rectangle', 'rectangle: rounded corners'),
    'triangle': ('等腰三角形','isosceles triangle'),
    'diamond': ('菱形','diamond'),
    'hex': ('六边形','hexagon'), 'star': ('五角星','star: 5 points','5-point star'),
    'arrow': ('右箭头', 'right arrow'), 'path': ('任意多边形: 形状','freeform: shape','freeform'),
    'line': ('直线','line'), 'connector': ('直线箭头','line arrow','arrow'),
    'bent': ('肘形连接符','elbow connector'), 'curve': ('曲线连接符','curved connector')
}


class Ribbon:
    def __init__(self, bridge):
        self.bridge = bridge
        self.owner = self.action = self.tool = self.last_tool = None
        self.visits = self.next_tick = self.selections = 0
        self.target_size = self.target_white = None
        self.stage = 'idle'
        self.colors = 0
        self.enabled = True

    def reserve(self, index, action, tick):
        if not self.enabled or self.owner is not None or tick < self.next_tick:
            return False
        kind, value = action
        if kind == 'text':
            tool = 'size' if value and self.last_tool != 'size' else 'font'
        elif kind == 'line':
            tool = 'shape'
        elif kind == 'shape':
            tool = 'fill' if self.last_tool == 'shape' and value and value[1] else 'shape'
        elif kind == 'arrange':
            tool = 'fill' if self.last_tool == 'arrange' and value else 'arrange'
        else:
            tool = 'arrange'
        if tool not in self.bridge.buttons or (tool == self.last_tool and tick < self.next_tick+36):
            return False
        self.owner, self.action, self.tool = index, action, tool
        self.stage = 'flight'
        return True

    def button(self):
        return tuple(self.bridge.buttons[self.tool])

    def open(self):
        result = self.bridge.open(self.tool)
        if not self.bridge.popup:
            return None
        self.visits += 1
        self.stage = 'open'
        self.target_size = self.target_white = None
        left, top, right, bottom = result['bounds']
        rows = result.get('rows', [])
        action = self.action
        if self.tool == 'size' and action.value:
            for i,(name,x,y) in enumerate(rows):
                if name.replace(',', '.') == format(action.value, 'g') and name.isascii():
                    self.target_size = (i,name)
                    return x,y
        elif (self.tool == 'fill' and action.tool == 'shape' and action.value and
              action.value[1] == 'FFFFFF'):
            for i,(name,x,y) in enumerate(rows):
                if name.lower() in ('white, background 1','白色, 背景 1'):
                    self.target_white = i
                    return x,y
        elif self.tool == 'shape':
            if action.tool == 'line':
                preset = ('line','connector','bent','curve')[action.value or 0]
            else:
                preset = action.value[0] if action.value else 'path'
            for name,x,y in reversed(rows):
                if name.lower() in PRESETS.get(preset, ()):
                    return x,y
        # The current value may be custom. Stay in the list's gutter. Do
        # not click the nearest font, color, group action or a destructive item.
        return left + max(5, (right-left)//13), top + (bottom-top)*2//5

    def apply_exact(self, selected):
        if selected and self.tool == 'fill' and self.target_white is not None and self.bridge.focused():
            if self.bridge.call('white %d' % self.target_white).get('applied'):
                self.colors += 1
                return True
            return False
        if not (self.target_size and self.tool == 'size' and selected and self.bridge.focused()):
            return False
        index, name = self.target_size
        result = self.bridge.call('size %d %s' % (index, name))
        if result.get('applied'):
            self.selections += 1
            return True
        return False

    def close(self, tick):
        self.bridge.dismiss()
        self.last_tool = self.tool
        self.next_tick = tick + (3 if self.visits < 3 else 38)
        self.owner = self.action = self.tool = self.target_size = self.target_white = None
        self.stage = 'idle'
