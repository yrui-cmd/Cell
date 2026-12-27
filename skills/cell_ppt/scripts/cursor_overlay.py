"""PowerPoint pointers. Publish one live surface and one visibility batch per tick."""

import math
import os
import time
from collections import deque
from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageDraw, ImageFont

from swarm_motion import LABEL_LIMIT, clamp


class CursorOverlay:
    TRAIL_SECONDS = 0.78
    ARROW = ((0, 0), (7, 28), (12, 20), (20, 31), (26, 26), (18, 17), (28, 14))

    def __init__(self, slide, width, height, colors):
        self.width, self.height = width, height
        self.palette = [tuple(bytes.fromhex(color)) for color in colors]
        # Small physical slides may still fill the editor on screen.
        sampling = max(2, 740 / width, 300 / height)
        self.scale = min(sampling, 1440 / width, 1080 / height)
        self.image = Image.new(
            "RGBA", (max(1, round(width * self.scale)), max(1, round(height * self.scale)))
        )
        self.unit = clamp(min(self.image.width / 1360, self.image.height / 780), 0.78, 1.12)
        self.frame = 0
        self.pending_visibility = {}
        self.native_by_key = {}
        self.last_snapshot = None
        self.last_time = time.perf_counter()
        self.trail_clock = 0.0
        self.slide_size = self.image.size
        self.leftroom = self.headroom = self.rightroom = 0
        self.ribbon = self.editor = None
        self.routes = [[] for _ in colors]
        self.histories = [deque(maxlen=112) for _ in colors]
        self.pointers = [SimpleNamespace(Left=0, Top=0, Visible=0) for _ in colors]
        self.pulses = {}
        self.arriving = False
        self.surface = None
        self.pulse_count = 0
        fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        font_path = fonts / "arialbd.ttf"
        self.label_font = (
            ImageFont.truetype(str(font_path), round(39 * self.unit))
            if font_path.exists()
            else ImageFont.load_default()
        )
        self.style(list(range(min(LABEL_LIMIT, len(colors)))))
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
                self.badges[index] = self.badge_sprite(f"AI {n+1:02d}", self.colors[index])
        self.arrows = [self.arrow_sprites(color) for color in self.colors]

    def attach(self, owner, window):
        self.detach()
        try:
            from desktop_cursor_surface import DesktopSurface

            self.surface = DesktopSurface(
                owner,
                window,
                self.width,
                self.height,
                toolbar=self.ribbon.bridge.buttons if self.ribbon else None,
                frame_width=self.slide_size[0],
            )
            self.set_insets(*self.surface.insets)
        except Exception as error:
            self.detach()
            raise RuntimeError("PowerPoint cursor surface unavailable") from error

    def set_insets(self, left, top, right):
        edges = tuple(max(0, int(v)) for v in (left, top, right))
        if edges != (self.leftroom, self.headroom, self.rightroom):
            self.leftroom, self.headroom, self.rightroom = edges
            self.image = Image.new(
                "RGBA", (self.slide_size[0] + edges[0] + edges[2], self.slide_size[1] + edges[1])
            )
            self.last_snapshot = None

    def screen_point(self, pixel):
        # The UI Automation peer and the surface both report physical pixels.
        x, y, right, bottom = self.surface.slide_bounds
        return (
            (pixel[0] - x) * self.width / (right - x),
            (pixel[1] - y) * self.height / (bottom - y),
        )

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
        return self.leftroom + round(x * self.scale), self.headroom + round(y * self.scale)

    def slide_point(self, xy):
        return (xy[0] - self.leftroom) / self.scale, (xy[1] - self.headroom) / self.scale

    def arrow_sprites(self, color):
        scale = 3 * self.unit
        sprite = Image.new("RGBA", (round(34 * scale), round(37 * scale)))
        draw = ImageDraw.Draw(sprite)
        draw.polygon(
            [((x + 3.2) * scale, (y + 4) * scale) for x, y in self.ARROW], fill=(15, 36, 71, 76)
        )
        points = [((x + 1.6) * scale, (y + 1.6) * scale) for x, y in self.ARROW]
        draw.line(points + [points[0]], fill="white", width=max(1, round(3 * scale)), joint="curve")
        draw.polygon(points, fill=color + (255,))
        result = []
        for press in (1, 0.83):
            a = sprite.resize(
                (round(34 * self.unit * press), round(37 * self.unit * press)),
                Image.Resampling.LANCZOS,
            )
            result.append(
                (
                    a,
                    a.transpose(Image.Transpose.FLIP_LEFT_RIGHT),
                    a.transpose(Image.Transpose.FLIP_TOP_BOTTOM),
                    a.transpose(Image.Transpose.ROTATE_180),
                )
            )
        return result

    def badge_sprite(self, text, color):
        width, height = round(61 * self.unit), round(25 * self.unit)
        sprite = Image.new("RGBA", (width * 3, height * 3))
        draw = ImageDraw.Draw(sprite)
        draw.rounded_rectangle(
            (1, 1, sprite.width - 2, sprite.height - 2),
            radius=15,
            fill=color + (255,),
            outline="white",
            width=3,
        )
        left, top, right, bottom = draw.textbbox((0, 0), text, font=self.label_font)
        draw.text(
            (
                (sprite.width - (right - left)) / 2 - left,
                (sprite.height - (bottom - top)) / 2 - top,
            ),
            text,
            font=self.label_font,
            fill="white",
        )
        return sprite.resize((width, height), Image.Resampling.LANCZOS)

    def pointer_visual(self, index, now):
        pointer, history = self.pointers[index], self.histories[index]
        route, self.routes[index] = self.routes[index], []
        if not pointer.Visible:
            history.clear()
            self.pulses.pop(index, None)
            return None, ()
        x, y = pointer.Left, pointer.Top
        if not (
            -self.leftroom / self.scale <= x <= self.width + self.rightroom / self.scale
            and -self.headroom / self.scale <= y <= self.height
        ):
            history.clear()
            return None, ()
        point = self.project(x, y)
        if not (0 <= point[0] <= self.image.width and 0 <= point[1] <= self.image.height):
            history.clear()
            return None, ()
        point = min(point[0], self.image.width - 1), min(point[1], self.image.height - 1)
        while history and now - history[0][0] > self.TRAIL_SECONDS:
            history.popleft()
        if history and route:
            # A slow host may paint only a few frames per arc. Keep the actual
            # intervening curve samples, independently of the Office refresh rate.
            last = history[-1][0]
            for k, vertex in enumerate(route, 1):
                if vertex != history[-1][1]:
                    history.append((last + (now - last) * k / (len(route) + 1), vertex))
        if not history or history[-1][1] != (x, y):
            history.append((now, (x, y)))
        else:
            history[-1] = (now, (x, y))
        segments, end, length = [], point, 0.0
        limit = min(830.0, max(self.slide_size) * 0.57)
        for timestamp, xy in reversed(history):
            start = self.project(*xy)
            distance = math.dist(start, end)
            if not distance:
                continue
            # Never bridge a teleport, focus change or disjoint contour.
            if distance > 0.36 * max(self.slide_size):
                break
            age = (now - timestamp) / self.TRAIL_SECONDS
            visible = clamp((limit - length) / distance)
            if not visible:
                break
            if visible < 1:
                start = tuple(round(b + (a - b) * visible) for a, b in zip(start, end))
            length += distance * visible
            fade = (1 - min(1, age) ** 1.5) * (1 - (min(1, length / limit)) ** 1.85)
            segments.append((start, end, max(4, round(243 * fade))))
            end = start
        return point, tuple(reversed(segments))

    def draw_trail(self, trail, color):
        """Supersample one small alpha mask, never a full slide per pointer."""
        if not trail:
            return
        points = [a for a, _, alpha in trail if alpha >= 8]
        if not points:
            return
        points.append(trail[-1][1])
        xs, ys = zip(*points)
        left, top = max(0, min(xs) - 5), max(0, min(ys) - 5)
        w, h = min(self.image.width, max(xs) + 6) - left, min(self.image.height, max(ys) + 6) - top
        if w < 1 or h < 1:
            return
        if w * h > 24576 and len(trail) > 3:
            half = len(trail) // 2
            self.draw_trail(trail[:half], color)
            self.draw_trail(trail[half:], color)
            return
        mask = Image.new("L", (2 * w, 2 * h))
        draw = ImageDraw.Draw(mask)
        strokes = []
        for (ax, ay), (bx, by), opacity in trail:
            if opacity < 8:
                continue
            coords = (
                (ax - left) * 2 + 1,
                (ay - top) * 2 + 1,
                (bx - left) * 2 + 1,
                (by - top) * 2 + 1,
            )
            width = max(1, round(self.unit * (1.2 + opacity / 35)))
            if opacity > 75:
                draw.line(coords, fill=opacity // 4, width=width + 4)
            strokes.append((coords, width, opacity))
        for coords, width, opacity in strokes:
            draw.line(coords, fill=opacity, width=width)
        ink = Image.new("RGBA", (w, h), color)
        ink.putalpha(mask.reduce(2))
        self.image.alpha_composite(ink, (left, top))

    def draw_badge(self, index, x, y, occupied):
        badge = self.badges[index]
        w, h = badge.size
        candidates = [
            (x + 20, y + 31),
            (x + 29, y - h + 4),
            (x - w - 11, y + 18),
            (x - w - 11, y - h - 6),
            (x + 17, y + 51),
        ]
        if x + w + 20 >= self.image.width and y + h + 31 >= self.image.height:
            candidates.insert(0, (x - w - 11, y - h - 8))

        def cost(pos):
            l, t = pos
            if l < 0 or t < 0 or l + w >= self.image.width or t + h >= self.image.height:
                return 1000
            return sum(
                1
                for a, b, c, d in occupied
                if l < c + 3 and t < d + 3 and l + w > a - 3 and t + h > b - 3
            )

        l, t = min(candidates, key=cost)
        l = max(0, min(l, self.image.width - w))
        t = max(0, min(t, self.image.height - h))
        occupied.append((l, t, l + w, t + h))
        self.image.alpha_composite(badge, (l, t))

    def draw_arrow(self, index, point, pressed):
        x, y = point
        choices = self.arrows[index][int(pressed)]
        flip_x = x + choices[0].width > self.image.width
        flip_y = y + choices[0].height > self.image.height
        sprite = choices[int(flip_x) + 2 * int(flip_y)]
        margin = round(1.6 * self.unit)
        x -= sprite.width - 1 - margin if flip_x else margin
        y -= sprite.height - 1 - margin if flip_y else margin
        self.image.alpha_composite(sprite, (x, y))

    def snapshot(self, now):
        # The capture client can wait for a full desktop frame between ticks.
        # Bound visual aging per tick so a delayed frame cannot erase the arc.
        elapsed = max(0.0, now - self.last_time)
        if elapsed > 1.0:
            for history in self.histories:
                history.clear()
        self.trail_clock += min(0.043, elapsed)
        result = []
        for index in range(len(self.pointers)):
            point, trail = self.pointer_visual(index, self.trail_clock)
            pulse = None
            if point is not None:
                if index in self.pulses:
                    x, y, stamp = self.pulses[index]
                    if stamp is None:
                        self.pulses[index] = (x, y, now)
                        stamp = now
                    age = (now - stamp) / 0.295
                    if age < 1:
                        pulse = (self.project(x, y), age)
                    else:
                        del self.pulses[index]
            result.append((point, trail, pulse))
        return result

    def paint(self, snapshot):
        self.image.paste((0, 0, 0, 0), (0, 0, *self.image.size))
        draw = ImageDraw.Draw(self.image)
        occupied = []
        for index, (point, trail, pulse) in enumerate(snapshot):
            color = self.colors[index]
            self.draw_trail(trail, color)
            if pulse:
                (x, y), age = pulse
                r = (1 - (1 - age) ** 3) * self.unit * 24 + 3
                for radius, alpha, stroke in ((r, 247, 2), (r * 1.3, 145, 1)):
                    draw.ellipse(
                        (x - radius, y - radius, x + radius, y + radius),
                        outline=color + (round(alpha * (1 - age) ** 1.7),),
                        width=stroke,
                    )
            if point:
                x, y = point
                occupied.append((x - 2, y - 2, x + 25, y + 30))
        owner = self.ribbon.owner if self.ribbon else None
        if not self.arriving:
            for i in self.badges:
                if i != owner and snapshot[i][0] is not None:
                    self.draw_badge(i, *snapshot[i][0], occupied)
        for i in reversed(range(len(snapshot))):
            point, pulse = snapshot[i][0], snapshot[i][-1]
            if point is not None and i != owner:
                self.draw_arrow(i, point, bool(pulse and pulse[1] < 0.25))
        if owner is not None:
            point, pulse = snapshot[owner][0], snapshot[owner][-1]
            if point is not None:
                self.draw_arrow(owner, point, bool(pulse and pulse[1] < 0.25))

    def publish(self):
        for visible in (False, True):
            names = tuple(
                name for name, value in self.pending_visibility.items() if value == visible
            )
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
        if self.surface is None:
            raise RuntimeError("Live editing requires the PowerPoint pointer surface")
        self.surface.present(self.image)
        self.last_snapshot = snapshot
        self.frame += 1

    def close(self):
        self.detach()
        self.native_by_key.clear()
