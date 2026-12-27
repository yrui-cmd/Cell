"""Temporary SU7 pointers. Publish one live surface and one visibility batch per tick."""
import math
import os
import tempfile
import time
from collections import deque
from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageDraw, ImageFont

from swarm_motion import LABEL_LIMIT, clamp


class CursorOverlay:
    TRAIL_SECONDS = .78
    ARROW = ((0, 0), (7, 28), (12, 20), (20, 31), (26, 26), (18, 17), (28, 14))
    HINT_SIZE = (88, 22)

    def __init__(self, slide, width, height, colors, *, trace_mode=False, native_edit=False):
        self.width, self.height = width, height
        self.palette = [tuple(bytes.fromhex(color)) for color in colors]
        # Small physical slides may still fill the editor on screen.
        sampling = 2 if trace_mode else max(2, 740 / width, 300 / height)
        self.scale = min(sampling, 1440 / width, 1080 / height)
        self.trace_mode = trace_mode
        self.image = Image.new('RGBA', (max(1, round(width * self.scale)), max(1, round(height * self.scale))))
        self.unit = clamp(min(self.image.width / 1360, self.image.height / 780), .78, 1.12)
        self.directory = tempfile.TemporaryDirectory(prefix='cell-ppt-cursors-')
        self.frame = 0
        self.pending_visibility = {}
        self.native_by_key = {}
        self.last_snapshot = None
        self.last_time = time.perf_counter()
        self.trail_clock = 0.
        self.slide_size = self.image.size
        self.leftroom = self.headroom = self.rightroom = 0
        self.ribbon = self.editor = None
        self.routes = [[] for _ in colors]
        self.histories = [deque(maxlen=112) for _ in colors]
        self.trace_paths = [()] * len(colors)
        self.pointers = [SimpleNamespace(Left=0, Top=0, Visible=0) for _ in colors]
        self.boxes = [SimpleNamespace(Left=0, Top=0, Width=1, Height=1, Visible=0) for _ in colors]
        self.bubbles = [SimpleNamespace(Left=0, Top=0, Visible=0,
            TextFrame=SimpleNamespace(TextRange=SimpleNamespace(Text=''))) for _ in colors]
        self.pulses = {}
        self.thumbnails = {}
        self.arriving = False
        self.surface = None
        self.pulse_count = self.fallbacks = 0
        fonts = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts'
        font_path = fonts / 'arialbd.ttf'
        self.font = (ImageFont.truetype(str(font_path), round(13 * self.unit))
                     if font_path.exists() else ImageFont.load_default())
        self.label_font = (ImageFont.truetype(str(font_path), round(39 * self.unit))
                           if font_path.exists() else ImageFont.load_default())
        self.style(list(range(min(LABEL_LIMIT, len(colors)))))
        self.shape = self.set_picture = None
        if not native_edit:
            self.shape = slide.Shapes.AddShape(1, 0, 0, width, height)
            self.shape.Name = 'SwarmCursorOverlay'
            self.shape.Line.Visible = 0
            self.shape.Visible = 0
            self.set_picture = self.shape.Fill.UserPicture
        self.shape_range = slide.Shapes.Range

    def style(self, primary):
        # The first three colors follow the same three lead workers for the whole page.
        order = list(primary[:LABEL_LIMIT])
        order += [i for i in range(len(self.palette)) if i not in order]
        self.colors = list(self.palette)
        self.badges = {}
        for n, index in enumerate(order):
            self.colors[index] = self.palette[n]
            if n < min(LABEL_LIMIT, len(primary)):
                self.badges[index] = self.badge_sprite(f'AI {n+1:02d}', self.colors[index])
        self.arrows = [self.arrow_sprites(color) for color in self.colors]

    def attach(self, owner, window):
        self.detach()
        try:
            from desktop_cursor_surface import DesktopSurface
            self.surface = DesktopSurface(owner, window, self.width, self.height,
                                          toolbar=self.ribbon.bridge.buttons if self.ribbon else None,
                                          frame_width=self.slide_size[0])
            self.set_insets(*self.surface.insets)
            if self.shape is not None:
                self.shape.Visible = 0
        except Exception as error:
            self.disable_surface(error)

    def set_insets(self, left, top, right):
        edges = tuple(max(0, int(v)) for v in (left, top, right)) if not self.trace_mode else (0,0,0)
        if edges != (self.leftroom, self.headroom, self.rightroom):
            self.leftroom, self.headroom, self.rightroom = edges
            self.image = Image.new('RGBA', (self.slide_size[0]+edges[0]+edges[2], self.slide_size[1]+edges[1]))
            self.last_snapshot = None

    def screen_point(self, pixel):
        # The UI Automation peer and the surface both report physical pixels.
        x, y, right, bottom = self.surface.slide_bounds
        return ((pixel[0]-x)*self.width/(right-x), (pixel[1]-y)*self.height/(bottom-y))

    def detach(self):
        if self.ribbon:
            self.ribbon.bridge.dismiss()
        if self.surface is not None:
            self.surface.close()
            self.surface = None
        self.last_snapshot = None
        self.pulses.clear()
        for history, route in zip(self.histories, self.routes):
            history.clear()
            route.clear()

    def disable_surface(self, error):
        self.detach()
        self.set_insets(0,0,0)
        if self.editor is not None:
            raise RuntimeError("PowerPoint cursor surface unavailable in native editing mode") from error
        self.fallbacks += 1
        print("ELEMENT_PLAYBACK_PICTURE_FALLBACK|" + type(error).__name__, flush=True)

    def show(self, name, visible=True):
        self.pending_visibility[name] = visible

    def click(self, index, *, reset=False):
        pointer = self.pointers[index]
        if reset:
            self.histories[index].clear()
            self.routes[index].clear()
        self.pulses[index] = (pointer.Left, pointer.Top, None)
        self.pulse_count += 1

    def project(self, x, y):
        return self.leftroom+round(x * self.scale), self.headroom+round(y * self.scale)

    def slide_point(self, xy):
        return (xy[0] - self.leftroom) / self.scale, (xy[1] - self.headroom) / self.scale

    def arrow_sprites(self, color):
        scale = 3 * self.unit
        sprite = Image.new('RGBA', (round(34 * scale), round(37 * scale)))
        draw = ImageDraw.Draw(sprite)
        draw.polygon([((x+3.2)*scale, (y+4)*scale) for x, y in self.ARROW], fill=(15, 36, 71, 76))
        points = [((x+1.6)*scale, (y+1.6)*scale) for x, y in self.ARROW]
        draw.line(points+[points[0]], fill='white', width=max(1, round(3*scale)), joint='curve')
        draw.polygon(points, fill=color+(255,))
        result = []
        for press in (1, .83):
            a = sprite.resize((round(34*self.unit*press), round(37*self.unit*press)),
                              Image.Resampling.LANCZOS)
            result.append((a, a.transpose(Image.Transpose.FLIP_LEFT_RIGHT),
                           a.transpose(Image.Transpose.FLIP_TOP_BOTTOM),
                           a.transpose(Image.Transpose.ROTATE_180)))
        return result

    def badge_sprite(self, text, color):
        width, height = round(61*self.unit), round(25*self.unit)
        sprite = Image.new('RGBA', (width * 3, height * 3))
        draw = ImageDraw.Draw(sprite)
        draw.rounded_rectangle((1, 1, sprite.width-2, sprite.height-2), radius=15,
                               fill=color+(255,), outline='white', width=3)
        left, top, right, bottom = draw.textbbox((0, 0), text, font=self.label_font)
        draw.text(((sprite.width - (right-left)) / 2 - left, (sprite.height - (bottom-top)) / 2 - top),
                  text, font=self.label_font, fill='white')
        return sprite.resize((width, height), Image.Resampling.LANCZOS)

    def draw_selection(self, draw, bounds, color):
        left, top = self.project(*bounds[:2])
        right, bottom = self.project(*bounds[2:])
        if right <= left or bottom <= top:
            return
        if not self.trace_mode:
            for x in range(self.leftroom, self.leftroom+self.slide_size[0], 12):
                draw.line((x, bottom, x+6, bottom), fill=color+(86,))
            for y in range(self.headroom, self.image.height, 12):
                draw.line((right, y, right, y+6), fill=color+(86,))
        draw.rectangle((left, top, right, bottom), fill=color+(10,), outline=color+(185,))
        handles = [(left, top), (left, bottom), (right, top), (right, bottom)]
        if right-left > 95 and bottom-top > 55:
            handles += [((right+left)//2, y) for y in (top, bottom)]
            handles += [(x, (bottom+top)//2) for x in (left, right)]
        for x, y in handles:
            draw.rectangle((x-3, y-3, x+3, y+3), fill='white', outline=color+(242,))

    def pointer_visual(self, index, now):
        pointer, history = self.pointers[index], self.histories[index]
        route, self.routes[index] = self.routes[index], []
        if not pointer.Visible:
            history.clear()
            self.pulses.pop(index, None)
            return None, ()
        x, y = pointer.Left, pointer.Top
        if not (-self.leftroom / self.scale <= x <= self.width+self.rightroom/self.scale
                and -self.headroom / self.scale <= y <= self.height):
            history.clear()
            return None, ()
        point = self.project(x, y)
        if not (0 <= point[0] <= self.image.width and 0 <= point[1] <= self.image.height):
            history.clear()
            return None, ()
        point = min(point[0], self.image.width-1), min(point[1], self.image.height-1)
        while history and now-history[0][0] > self.TRAIL_SECONDS:
            history.popleft()
        if history and route and not self.trace_mode:
            # A slow host may paint only a few frames per arc. Keep the actual
            # intervening curve samples, independently of the Office refresh rate.
            last = history[-1][0]
            for k, vertex in enumerate(route, 1):
                if vertex != history[-1][1]:
                    history.append((last+(now-last)*k/(len(route)+1), vertex))
        if self.trace_mode and history and self.last_snapshot and self.trace_paths[index]:
            # Include intermediate corners between two display samples. A straight
            # chord through a sharp turn would draw outside the native outline.
            previous = self.last_snapshot[index][4]
            current = self.trace_paths[index]
            if not previous or len(previous) != len(current):
                history.clear()
            else:
                start = max(0, len(previous[-1]) - 1, len(current[-1]) - history.maxlen)
                for vertex in current[-1][start:-1]:
                    if history[-1][1] != vertex:
                        history.append((now, vertex))
        if not history or history[-1][1] != (x, y):
            history.append((now, (x, y)))
        else:
            history[-1] = (now, (x, y))
        segments, end, length = [], point, 0.
        limit = min(830., max(self.slide_size) * .57)
        for timestamp, xy in reversed(history):
            start = self.project(*xy)
            distance = math.dist(start, end)
            if not distance:
                continue
            # Never bridge a teleport, focus change or disjoint contour.
            if distance > .36 * max(self.slide_size):
                break
            age = (now-timestamp) / self.TRAIL_SECONDS
            visible = clamp((limit-length)/distance)
            if not visible:
                break
            if visible < 1:
                start = tuple(round(b+(a-b)*visible) for a,b in zip(start,end))
            length += distance*visible
            fade = (1 - min(1, age)**1.5) * (1 - (min(1, length/limit))**1.85)
            segments.append((start, end, max(4, round(243*fade))))
            end = start
        return point, tuple(reversed(segments))

    def draw_trail(self, trail, color):
        """Supersample one small alpha mask, never a full slide per pointer."""
        if not trail:
            return
        points = [a for a,_,alpha in trail if alpha >= 8]
        if not points:
            return
        points.append(trail[-1][1])
        xs, ys = zip(*points)
        left,top = max(0,min(xs)-5),max(0,min(ys)-5)
        w,h = min(self.image.width,max(xs)+6)-left,min(self.image.height,max(ys)+6)-top
        if w<1 or h<1:
            return
        if w*h > 24576 and len(trail)>3:
            half = len(trail)//2
            self.draw_trail(trail[:half], color)
            self.draw_trail(trail[half:], color)
            return
        mask = Image.new('L', (2*w, 2*h))
        draw = ImageDraw.Draw(mask)
        strokes = []
        for (ax,ay),(bx,by),opacity in trail:
            if opacity < 8:
                continue
            coords = ((ax-left)*2+1,(ay-top)*2+1,(bx-left)*2+1,(by-top)*2+1)
            width = max(1,round(self.unit*(1.2 + opacity/35)))
            if opacity > 75:
                draw.line(coords, fill=opacity//4, width=width+4)
            strokes.append((coords,width,opacity))
        for coords,width,opacity in strokes:
            draw.line(coords, fill=opacity, width=width)
        ink = Image.new('RGBA',(w,h),color)
        ink.putalpha(mask.reduce(2))
        self.image.alpha_composite(ink, (left,top))

    def draw_badge(self, index, x, y, occupied):
        badge = self.badges[index]
        w, h = badge.size
        candidates = [(x+20, y+31), (x+29, y-h+4), (x-w-11, y+18),
                      (x-w-11, y-h-6), (x+17, y+51)]
        if x+w+20 >= self.image.width and y+h+31 >= self.image.height:
            candidates.insert(0, (x-w-11, y-h-8))

        def cost(pos):
            l, t = pos
            if l < 0 or t < 0 or l+w >= self.image.width or t+h >= self.image.height:
                return 1000
            return sum(1 for a, b, c, d in occupied
                       if l < c+3 and t < d+3 and l+w > a-3 and t+h > b-3)
        l, t = min(candidates, key=cost)
        l = max(0, min(l, self.image.width-w))
        t = max(0, min(t, self.image.height-h))
        occupied.append((l, t, l+w, t+h))
        self.image.alpha_composite(badge, (l, t))

    def draw_arrow(self, index, point, pressed):
        x, y = point
        choices = self.arrows[index][int(pressed)]
        flip_x = x + choices[0].width > self.image.width
        flip_y = y + choices[0].height > self.image.height
        sprite = choices[int(flip_x)+2*int(flip_y)]
        margin = round(1.6*self.unit)
        x -= sprite.width-1-margin if flip_x else margin
        y -= sprite.height-1-margin if flip_y else margin
        self.image.alpha_composite(sprite, (x, y))

    def snapshot(self, now):
        # The capture client can wait for a full desktop frame between ticks.
        # Bound visual aging per tick so a delayed frame cannot erase the arc.
        elapsed = max(0., now-self.last_time)
        if elapsed > 1.0:
            for history in self.histories:
                history.clear()
        self.trail_clock += min(.043, elapsed) if not self.trace_mode else elapsed
        result = []
        for index, (box, bubble) in enumerate(zip(self.boxes, self.bubbles)):
            point, trail = self.pointer_visual(index, self.trail_clock)
            selection = hint = pulse = None
            if point is not None:
                if box.Visible:
                    selection = box.Left, box.Top, box.Left + box.Width, box.Top + box.Height
                if bubble.Visible:
                    hint = (bubble.Left, bubble.Top, bubble.TextFrame.TextRange.Text)
                if index in self.pulses:
                    x, y, stamp = self.pulses[index]
                    if stamp is None:
                        self.pulses[index] = (x, y, now)
                        stamp = now
                    age = (now-stamp) / .295
                    if age < 1:
                        pulse = (self.project(x, y), age)
                    else:
                        del self.pulses[index]
            result.append((point, trail, selection, hint, self.trace_paths[index], pulse))
        return result

    def paint(self, snapshot):
        self.image.paste((0, 0, 0, 0), (0, 0, *self.image.size))
        draw = ImageDraw.Draw(self.image)
        occupied = []
        for i, (point, _, selection, _, _, _) in enumerate(snapshot):
            if not point or not selection:
                continue
            key = getattr(self.boxes[i], 'thumbnail', None)
            if key in self.thumbnails:
                x, y = self.project(*selection[:2])
                right, bottom = self.project(*selection[2:])
                w, h = right - x, bottom - y
                if 2 < w <= self.image.width * 2 and 2 < h <= self.image.height * 2:
                    picture = self.thumbnails[key].resize((w, h), Image.Resampling.BILINEAR)
                    self.image.alpha_composite(picture, (x, y))
        for index, (point, trail, selection, hint, outline, pulse) in enumerate(snapshot):
            color = self.colors[index]
            if selection:
                self.draw_selection(draw, selection, color)
            for contour in outline:
                uv = [self.project(*v) for v in contour]
                if len(uv) > 1:
                    draw.line(uv, fill=color+(229,), width=max(2, round(self.unit*2.3)), joint='curve')
                elif uv:
                    draw.point(uv[0], fill=color+(245,))
            self.draw_trail(trail, color)
            if pulse:
                (x, y), age = pulse
                r = (1-(1-age)**3) * self.unit * 24 + 3
                for radius, alpha, stroke in ((r, 247, 2), (r*1.3, 145, 1)):
                    draw.ellipse((x-radius, y-radius, x+radius, y+radius),
                                 outline=color+(round(alpha*(1-age)**1.7),), width=stroke)
            if point:
                x, y = point
                occupied.append((x-2, y-2, x+25, y+30))
            if hint:
                x, y = self.project(*hint[:2])
                caption = hint[2]
                w = round(draw.textlength(caption, font=self.font)) + 14
                x, y = max(0, min(self.image.width-w, x)), max(0, min(self.image.height-22, y))
                draw.rounded_rectangle((x, y, x+w, y+21), radius=5, fill='white', outline=color+(232,))
                draw.text((x+7, y+10), caption, font=self.font, fill=color, anchor='lm')
                occupied.append((x, y, x+w, y+21))
        owner = self.ribbon.owner if self.ribbon else None
        if not self.arriving:
            for i in self.badges:
                if i != owner and snapshot[i][0] is not None:
                    self.draw_badge(i, *snapshot[i][0], occupied)
        for i in reversed(range(len(snapshot))):
            point, pulse = snapshot[i][0], snapshot[i][-1]
            if point is not None and i != owner:
                self.draw_arrow(i, point, bool(pulse and pulse[1] < .25))
        if owner is not None:
            point, pulse = snapshot[owner][0], snapshot[owner][-1]
            if point is not None:
                self.draw_arrow(owner, point, bool(pulse and pulse[1] < .25))

    def publish(self, pacer=None):
        for visible in (False, True):
            names = tuple(name for name, value in self.pending_visibility.items() if value == visible)
            if not names:
                continue
            value = -1 if visible else 0
            if len(names) == 1 and names[0] in self.native_by_key:
                self.native_by_key[names[0]].Visible = value
            else:
                try:
                    self.shape_range(names).Visible = value
                except Exception:
                    if not all(name in self.native_by_key for name in names):
                        raise
                    for name in names:
                        self.native_by_key[name].Visible = value
        self.pending_visibility.clear()
        now = time.perf_counter()
        snapshot = self.snapshot(now)
        self.last_time = now
        if snapshot == self.last_snapshot:
            return
        self.paint(snapshot)
        points = [item[0] for item in snapshot]
        if pacer is not None:
            pacer.before_display(points)
        if self.surface is not None:
            try:
                self.surface.present(self.image)
            except Exception as error:
                self.disable_surface(error)
                snapshot = self.snapshot(now)
                self.paint(snapshot)
        if self.surface is None:
            if self.editor is not None or self.set_picture is None:
                raise RuntimeError('Live PowerPoint editing requires an active editor')
            path = Path(self.directory.name) / f'frame-{self.frame:06d}.png'
            self.image.save(path, compress_level=1)
            self.set_picture(str(path))
            if self.frame == 0 or not self.shape.Visible:
                self.shape.Visible = -1
            # UserPicture has imported the previous bitmap. Bound disk use on long contours.
            if self.frame >= 2:
                (path.parent / f'frame-{self.frame-2:06d}.png').unlink(missing_ok=True)
        if pacer is not None:
            pacer.displayed(points)
        self.last_snapshot = snapshot
        self.frame += 1

    def close(self):
        self.detach()
        self.native_by_key.clear()
        self.directory.cleanup()
