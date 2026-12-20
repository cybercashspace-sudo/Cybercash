"""Lightweight, time-limited Christmas snow and Santa overlay."""

from __future__ import annotations

import math
import random

from kivy.clock import Clock
from kivy.graphics import Color, Ellipse, Line, Rectangle, RoundedRectangle, Triangle
from kivy.metrics import dp
from kivy.uix.label import Label
from kivy.uix.widget import Widget


class ChristmasSnowOverlay(Widget):
    """A five-second, touch-through seasonal overlay built from light vector shapes."""

    def __init__(self, duration: float = 5.0, **kwargs):
        kwargs.setdefault("size_hint", (1, 1))
        kwargs.setdefault("pos", (0, 0))
        super().__init__(**kwargs)
        self._rng = random.Random()
        self._flakes = []
        self._sparkles = []
        self._tick_event = None
        self._end_event = None
        self._finished = False
        self._elapsed = 0.0
        self._duration = min(5.0, max(0.1, float(duration)))
        self._santa = {}
        self._flag_label = None
        self._message = None

        with self.canvas:
            # The greeting sits above the screen content with a soft navy backing.
            Color(0.035, 0.075, 0.16, 0.82)
            banner = RoundedRectangle(radius=[dp(12)])

            # Three sizes and speeds create depth without texture-heavy effects.
            for index in range(28):
                layer = index % 3
                diameter = self._rng.uniform(dp(2.0 + layer * 0.6), dp(3.8 + layer * 1.0))
                x, y = self._rng.random(), self._rng.random()
                speed = self._rng.uniform(dp(42 + layer * 14), dp(65 + layer * 20))
                drift = self._rng.uniform(dp(5), dp(16))
                phase = self._rng.uniform(0.0, math.tau)
                color = Color(0.86, 0.95, 1.0, self._rng.uniform(0.48, 0.9))
                flake = Ellipse(size=(diameter, diameter))
                self._flakes.append([flake, color, x, y, speed, diameter, drift, phase])

            # Five warm glints pulse gently between the flakes.
            for _ in range(5):
                x, y = self._rng.random(), self._rng.random()
                phase = self._rng.uniform(0.0, math.tau)
                size = dp(self._rng.uniform(3.0, 5.2))
                glow_color = Color(1.0, 0.84, 0.48, 0.0)
                glow = Ellipse(size=(size * 2.4, size * 2.4))
                core_color = Color(1.0, 0.98, 0.88, 0.0)
                core = Ellipse(size=(size, size))
                self._sparkles.append([glow, glow_color, core, core_color, x, y, phase, size])

            # Vector Santa: coat, boots, face, beard, hat, and a small flag.
            Color(0.78, 0.06, 0.12, 1.0)
            coat = RoundedRectangle(radius=[dp(7)])
            Color(0.12, 0.07, 0.06, 1.0)
            belt = Rectangle()
            Color(1.0, 0.77, 0.2, 1.0)
            buckle = RoundedRectangle(radius=[dp(2)])
            Color(0.18, 0.09, 0.07, 1.0)
            boots = Ellipse()
            Color(0.98, 0.76, 0.56, 1.0)
            face = Ellipse()
            Color(0.98, 0.98, 1.0, 1.0)
            beard = Ellipse()
            mustache_left = Ellipse()
            mustache_right = Ellipse()
            Color(0.12, 0.08, 0.08, 1.0)
            eye_left = Ellipse()
            eye_right = Ellipse()
            Color(0.78, 0.06, 0.12, 1.0)
            hat = Triangle()
            Color(0.98, 0.98, 1.0, 1.0)
            hat_band = RoundedRectangle(radius=[dp(3)])
            pompom = Ellipse()

            Color(0.98, 0.76, 0.25, 1.0)
            flag_pole = Line(points=[], width=dp(1.6))
            Color(0.055, 0.11, 0.22, 1.0)
            flag = RoundedRectangle(radius=[dp(4)])
            Color(0.98, 0.76, 0.25, 0.95)
            flag_border = Line(points=[], width=dp(1))

        self._banner = banner
        self._santa = {
            "coat": coat, "belt": belt, "buckle": buckle, "boots": boots,
            "face": face, "beard": beard, "mustache_left": mustache_left,
            "mustache_right": mustache_right, "eye_left": eye_left,
            "eye_right": eye_right, "hat": hat, "hat_band": hat_band,
            "pompom": pompom, "flag_pole": flag_pole, "flag": flag,
            "flag_border": flag_border,
        }

        self._message = Label(
            text="Merry Christmas from CYBER CASH!",
            color=(1.0, 1.0, 1.0, 1.0),
            bold=True,
            font_size=dp(12),
            halign="center",
            valign="middle",
            size_hint=(None, None),
            disabled=True,
        )
        self.add_widget(self._message)
        self._flag_label = Label(
            text="CYBER CASH",
            color=(1.0, 0.9, 0.62, 1.0),
            bold=True,
            font_size=dp(8),
            halign="center",
            valign="middle",
            size_hint=(None, None),
            disabled=True,
        )
        self.add_widget(self._flag_label)

        # Kivy property bindings pass (widget, new_value); accept both safely.
        self.bind(size=self._position_particles, pos=self._position_particles)
        self._position_particles()
        self._tick_event = Clock.schedule_interval(self._tick, 1 / 24.0)
        self._end_event = Clock.schedule_once(self._finish, self._duration)

    def _position_particles(self, *_args) -> None:
        width = max(1.0, float(self.width))
        height = max(1.0, float(self.height))
        left, bottom = float(self.x), float(self.y)

        for flake, _color, x, y, _speed, diameter, drift, phase in self._flakes:
            sway = math.sin(self._elapsed * 1.5 + phase) * drift
            wind = math.sin(self._elapsed * 0.55 + phase * 0.2) * dp(5)
            flake.pos = (left + x * width + sway + wind, bottom + y * height)
            flake.size = (diameter, diameter)

        for glow, _glow_color, core, _core_color, x, y, _phase, size in self._sparkles:
            center_x, center_y = left + x * width, bottom + y * height
            glow.size = (size * 2.4, size * 2.4)
            glow.pos = (center_x - size * 0.7, center_y - size * 0.7)
            core.size = (size, size)
            core.pos = (center_x, center_y)

        # Santa drifts down in a five-second arc with a soft bob and wind sway.
        progress = min(1.0, max(0.0, self._elapsed / self._duration))
        sway = math.sin(self._elapsed * 2.1) * dp(9)
        bob = math.sin(self._elapsed * 4.2) * dp(2.5)
        center_x = left + width * (0.10 + progress * 0.62) + sway
        center_y = bottom + height * (1.08 - progress * 1.28) + bob
        santa = self._santa
        santa_width = dp(36)

        santa["coat"].pos = (center_x - santa_width / 2, center_y - dp(21))
        santa["coat"].size = (santa_width, dp(29))
        santa["belt"].pos = (center_x - santa_width / 2, center_y - dp(12))
        santa["belt"].size = (santa_width, dp(4))
        santa["buckle"].pos = (center_x - dp(3), center_y - dp(13))
        santa["buckle"].size = (dp(6), dp(6))
        santa["boots"].pos = (center_x - dp(15), center_y - dp(24))
        santa["boots"].size = (dp(11), dp(7))
        santa["face"].pos = (center_x - dp(12), center_y + dp(3))
        santa["face"].size = (dp(24), dp(24))
        santa["beard"].pos = (center_x - dp(12), center_y - dp(2))
        santa["beard"].size = (dp(24), dp(16))
        santa["mustache_left"].pos = (center_x - dp(8), center_y + dp(2))
        santa["mustache_left"].size = (dp(9), dp(5))
        santa["mustache_right"].pos = (center_x - dp(1), center_y + dp(2))
        santa["mustache_right"].size = (dp(9), dp(5))
        santa["eye_left"].pos = (center_x - dp(6), center_y + dp(14))
        santa["eye_left"].size = (dp(2), dp(2))
        santa["eye_right"].pos = (center_x + dp(4), center_y + dp(14))
        santa["eye_right"].size = (dp(2), dp(2))
        santa["hat"].points = [
            center_x - dp(12), center_y + dp(21),
            center_x + dp(11), center_y + dp(21),
            center_x + dp(5), center_y + dp(34),
        ]
        santa["hat_band"].pos = (center_x - dp(13), center_y + dp(19))
        santa["hat_band"].size = (dp(26), dp(5))
        santa["pompom"].pos = (center_x + dp(2), center_y + dp(30))
        santa["pompom"].size = (dp(8), dp(8))

        # Flag width ripples slightly like fabric while staying with Santa.
        flag_x, flag_y = center_x + dp(18), center_y + dp(10)
        flag_width = min(dp(88), max(dp(64), width * 0.28))
        flag_width += math.sin(self._elapsed * 5.0) * dp(2)
        flag_height = dp(23)
        santa["flag_pole"].points = [
            flag_x, flag_y - dp(9), flag_x, flag_y + dp(19)
        ]
        santa["flag"].pos = (flag_x + dp(1), flag_y)
        santa["flag"].size = (flag_width, flag_height)
        santa["flag_border"].points = [
            flag_x + dp(1), flag_y,
            flag_x + flag_width, flag_y,
            flag_x + flag_width, flag_y + flag_height,
            flag_x + dp(1), flag_y + flag_height,
            flag_x + dp(1), flag_y,
        ]
        self._flag_label.size = (flag_width - dp(4), flag_height)
        self._flag_label.pos = (flag_x + dp(3), flag_y)

        banner_width = min(max(dp(220), width - dp(32)), dp(320))
        banner_height = dp(34)
        banner_x = left + (width - banner_width) / 2
        banner_y = bottom + height - dp(52)
        self._banner.pos = (banner_x, banner_y)
        self._banner.size = (banner_width, banner_height)
        self._message.size = (banner_width - dp(12), banner_height)
        self._message.pos = (banner_x + dp(6), banner_y)

    def _tick(self, dt: float):
        if self._finished:
            return False
        step = min(max(float(dt), 0.0), 0.08)
        self._elapsed = min(self._duration, self._elapsed + step)
        height = max(1.0, float(self.height))

        for flake in self._flakes:
            flake[3] -= (flake[4] * step) / height
            if flake[3] < -0.05:
                flake[2] = self._rng.random()
                flake[3] = self._rng.uniform(1.02, 1.2)

        for sparkle in self._sparkles:
            pulse = (math.sin(self._elapsed * 3.0 + sparkle[6]) + 1.0) * 0.5
            sparkle[1].a = 0.07 + pulse * 0.14
            sparkle[3].a = 0.2 + pulse * 0.5
            sparkle[5] += step * 0.008
            if sparkle[5] > 1.05:
                sparkle[5] = -0.05
                sparkle[4] = self._rng.random()

        self._position_particles()
        return True

    def _finish(self, *_args):
        if self._finished:
            return
        self._finished = True
        self._tick_event = None
        self._end_event = None
        if self.parent is not None:
            self.parent.remove_widget(self)

    def on_touch_down(self, touch):
        return False

    def on_touch_move(self, touch):
        return False

    def on_touch_up(self, touch):
        return False

    def on_parent(self, _instance, parent):
        if parent is None and not self._finished:
            self._finished = True
            if self._tick_event is not None:
                self._tick_event.cancel()
                self._tick_event = None
            if self._end_event is not None:
                self._end_event.cancel()
                self._end_event = None
