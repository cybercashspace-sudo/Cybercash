"""Short-lived, low-cost snow overlay for the seasonal startup flow."""

from __future__ import annotations

import random

from kivy.clock import Clock
from kivy.graphics import Color, Ellipse
from kivy.metrics import dp
from kivy.uix.widget import Widget


class ChristmasSnowOverlay(Widget):
    """Draw a small set of falling snowflakes for a fixed, brief duration."""

    def __init__(self, duration: float = 2.0, **kwargs):
        kwargs.setdefault("size_hint", (1, 1))
        kwargs.setdefault("pos", (0, 0))
        super().__init__(**kwargs)
        self._rng = random.Random()
        self._flakes = []
        self._tick_event = None
        self._end_event = None
        self._finished = False
        self._duration = max(0.1, float(duration))

        with self.canvas:
            Color(0.90, 0.97, 1.0, 0.82)
            for _ in range(22):
                diameter = self._rng.uniform(dp(2.2), dp(5.0))
                x = self._rng.random()
                y = self._rng.random()
                speed = self._rng.uniform(dp(58), dp(112))
                flake = Ellipse(size=(diameter, diameter))
                self._flakes.append([flake, x, y, speed])

        self.bind(size=self._position_flakes, pos=self._position_flakes)
        self._position_flakes()
        self._tick_event = Clock.schedule_interval(self._tick, 1 / 24.0)
        self._end_event = Clock.schedule_once(self._finish, self._duration)

    def _position_flakes(self, *_args):
        width = max(0.0, float(self.width))
        height = max(0.0, float(self.height))
        left = float(self.x)
        bottom = float(self.y)
        for flake, x, y, _speed in self._flakes:
            diameter = flake.size[0]
            flake.pos = (left + x * width, bottom + y * height)
            flake.size = (diameter, diameter)

    def _tick(self, dt: float):
        if self._finished:
            return False
        height = max(1.0, float(self.height))
        step = min(max(float(dt), 0.0), 0.08)
        for item in self._flakes:
            item[2] -= (item[3] * step) / height
            if item[2] < -0.04:
                item[1] = self._rng.random()
                item[2] = self._rng.uniform(1.02, 1.18)
        self._position_flakes()
        return True

    def _finish(self, *_args):
        if self._finished:
            return
        self._finished = True
        self._tick_event = None
        self._end_event = None
        if self.parent is not None:
            self.parent.remove_widget(self)

    def on_parent(self, _instance, parent):
        if parent is None and not self._finished:
            self._finished = True
            if self._tick_event is not None:
                self._tick_event.cancel()
                self._tick_event = None
            if self._end_event is not None:
                self._end_event.cancel()
                self._end_event = None

