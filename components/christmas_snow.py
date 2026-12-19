"""Lightweight, time-limited Christmas snow and sparkle overlay."""

from __future__ import annotations

import math
import random

from kivy.clock import Clock
from kivy.graphics import Color, Ellipse
from kivy.metrics import dp
from kivy.uix.widget import Widget


class ChristmasSnowOverlay(Widget):
    """Draw gently drifting flakes and twinkles for a short screen transition."""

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

        with self.canvas:
            # Three subtle size/speed layers add depth without expensive effects.
            for index in range(28):
                layer = index % 3
                diameter = self._rng.uniform(dp(2.0 + layer * 0.6), dp(3.8 + layer * 1.0))
                x = self._rng.random()
                y = self._rng.random()
                speed = self._rng.uniform(dp(42 + layer * 14), dp(65 + layer * 20))
                drift = self._rng.uniform(dp(5), dp(16))
                phase = self._rng.uniform(0.0, math.tau)
                color = Color(0.86, 0.95, 1.0, self._rng.uniform(0.48, 0.9))
                flake = Ellipse(size=(diameter, diameter))
                self._flakes.append([flake, color, x, y, speed, diameter, drift, phase])

            # A few warm/cool glints pulse softly between falling flakes.
            for index in range(5):
                x = self._rng.random()
                y = self._rng.random()
                phase = self._rng.uniform(0.0, math.tau)
                size = dp(self._rng.uniform(3.0, 5.2))
                glow_color = Color(1.0, 0.84, 0.48, 0.0)
                glow = Ellipse(size=(size * 2.4, size * 2.4))
                core_color = Color(1.0, 0.98, 0.88, 0.0)
                core = Ellipse(size=(size, size))
                self._sparkles.append([glow, glow_color, core, core_color, x, y, phase, size])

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

    def _tick(self, dt: float):
        if self._finished:
            return False
        step = min(max(float(dt), 0.0), 0.08)
        self._elapsed += step
        height = max(1.0, float(self.height))

        for item in self._flakes:
            item[3] -= (item[4] * step) / height
            if item[3] < -0.05:
                item[2] = self._rng.random()
                item[3] = self._rng.uniform(1.02, 1.2)

        for item in self._sparkles:
            pulse = (math.sin(self._elapsed * 3.0 + item[6]) + 1.0) * 0.5
            item[1].a = 0.07 + pulse * 0.14
            item[3].a = 0.2 + pulse * 0.5
            item[5] += step * 0.008
            if item[5] > 1.05:
                item[5] = -0.05
                item[4] = self._rng.random()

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
        # Keep the visual overlay from blocking the screen underneath.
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
