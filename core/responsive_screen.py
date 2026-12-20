from __future__ import annotations

import threading

from kivy.clock import Clock
from kivy.core.window import Window
from kivy.graphics import Color, Rectangle
from kivy.metrics import dp
from kivy.properties import BooleanProperty, NumericProperty
from kivy.uix.floatlayout import FloatLayout
from kivy.uix.scrollview import ScrollView
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.card import MDCard
from kivymd.uix.label import MDLabel
from kivymd.uix.screen import MDScreen

from components.refresh_indicator import RefreshIndicator
from core.bottom_nav import BottomNavBar  # noqa: F401
from core.pull_refresh import PullToRefreshMixin
from core.navigation import navigate_back


class BrandedLoadingOverlay(FloatLayout):
    """Full-screen CYBER CASH progress overlay that blocks duplicate taps."""

    active = BooleanProperty(False)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.size_hint = (1, 1)
        self.opacity = 0
        self.disabled = True
        with self.canvas.before:
            self._shade_color = Color(0.015, 0.025, 0.04, 0.68)
            self._shade = Rectangle(pos=self.pos, size=self.size)
        self.bind(pos=self._sync_shade, size=self._sync_shade, active=self._sync_active)

        panel = MDCard(
            orientation="vertical",
            size_hint=(None, None),
            size=(dp(272), dp(132)),
            pos_hint={"center_x": 0.5, "center_y": 0.5},
            padding=dp(18),
            spacing=dp(12),
            radius=[dp(22)],
            md_bg_color=(0.07, 0.09, 0.12, 1),
            line_color=(0.82, 0.68, 0.22, 0.42),
            elevation=6,
        )
        brand = MDLabel(
            text="CYBER CASH",
            halign="center",
            bold=True,
            theme_text_color="Custom",
            text_color=(0.94, 0.80, 0.44, 1),
            font_size="16sp",
            size_hint_y=None,
            height=dp(24),
        )
        status_row = MDBoxLayout(
            orientation="horizontal",
            size_hint=(None, None),
            size=(dp(190), dp(28)),
            spacing=dp(10),
            pos_hint={"center_x": 0.5},
        )
        self._indicator = RefreshIndicator(
            state="loading",
            active=True,
            show_text=False,
            size_hint=(None, None),
            size=(dp(22), dp(24)),
        )
        status = MDLabel(
            text="Please wait...",
            halign="left",
            theme_text_color="Custom",
            text_color=(0.86, 0.88, 0.91, 1),
            font_size="14sp",
        )
        status_row.add_widget(self._indicator)
        status_row.add_widget(status)
        panel.add_widget(brand)
        panel.add_widget(status_row)
        self.add_widget(panel)
        self.bind(size=self._fit_panel)
        Clock.schedule_once(self._fit_panel, 0)
        self._sync_active()

    def _sync_shade(self, *_args):
        self._shade.pos = self.pos
        self._shade.size = self.size

    def _fit_panel(self, *_args):
        panel = self.children[0] if self.children else None
        if panel is not None:
            panel.width = max(dp(220), min(dp(272), self.width - dp(32)))

    def _sync_active(self, *_args):
        active = bool(self.active)
        self.opacity = 1 if active else 0
        self.disabled = not active
        self._indicator.active = active

    def on_touch_down(self, touch):
        if self.active and self.collide_point(*touch.pos):
            return True
        return super().on_touch_down(touch)

    def on_touch_up(self, touch):
        if self.active and self.collide_point(*touch.pos):
            return True
        return super().on_touch_up(touch)


class ResponsiveScreen(PullToRefreshMixin, MDScreen):
    """Adds responsive layout and a shared CYBER CASH loading overlay."""

    _SWIPE_BACK_KEY = "_cybercash_screen_swipe_start"

    content_max_width = NumericProperty(460.0)
    content_max_width_tablet = NumericProperty(620.0)
    content_max_width_desktop = NumericProperty(720.0)
    layout_scale = NumericProperty(1.0)
    text_scale = NumericProperty(1.0)
    icon_scale = NumericProperty(1.0)
    compact_mode = BooleanProperty(False)
    tablet_mode = BooleanProperty(False)
    quick_action_cols = NumericProperty(4)
    screen_loading = BooleanProperty(False)
    _REQUEST_BUSY_PROPERTIES = (
        "loading", "processing", "submitting", "is_submitting", "request_busy",
        "request_in_flight", "is_loading", "loading_data", "refreshing", "is_refreshing",
        "saving", "uploading", "deposit_busy", "transfer_busy", "escrow_busy",
        "loan_refresh_busy", "loan_submit_busy", "repayment_busy", "card_refresh_busy",
        "card_request_busy", "card_action_busy", "email_change_loading", "dashboard_syncing",
    )

    def __init__(self, **kwargs):
        self._layout_refresh_event = None
        self._window_bound = False
        self._request_activity_count = 0
        self._request_activity_lock = threading.RLock()
        super().__init__(**kwargs)
        # ScreenManager retains visited screens for fast navigation. Keep the
        # global Window binding active only while this screen is on-screen.
        self.bind(on_pre_enter=self._on_screen_pre_enter, on_leave=self._on_screen_leave)
        self._refresh_responsive_metrics()
        if getattr(self, "_branded_loading_overlay", None) is None:
            self._branded_loading_overlay = BrandedLoadingOverlay()
            self._branded_loading_overlay.active = bool(self.screen_loading)
            self.add_widget(self._branded_loading_overlay)
        self._schedule_layout_refresh()

    def _on_screen_pre_enter(self, *_args) -> None:
        self._bind_window_resize()
        self._schedule_layout_refresh()

    def _on_screen_leave(self, *_args) -> None:
        self._cancel_layout_refresh()
        self._unbind_window_resize()

    def _bind_window_resize(self) -> None:
        if self._window_bound:
            return
        Window.bind(size=self._on_window_resize)
        self._window_bound = True

    def _unbind_window_resize(self) -> None:
        if not self._window_bound:
            return
        try:
            Window.unbind(size=self._on_window_resize)
        except Exception:
            pass
        finally:
            self._window_bound = False

    def _cancel_layout_refresh(self) -> None:
        event = getattr(self, "_layout_refresh_event", None)
        if event is None:
            return
        try:
            event.cancel()
        except Exception:
            pass
        finally:
            self._layout_refresh_event = None

    def _schedule_layout_refresh(self, delay: float = 0) -> None:
        self._cancel_layout_refresh()
        self._layout_refresh_event = Clock.schedule_once(lambda _dt: self._refresh_and_apply_layout(), delay)

    def on_kv_post(self, _base_widget):
        super().on_kv_post(_base_widget)
        available = self.properties()
        for name in self._REQUEST_BUSY_PROPERTIES:
            if name in available:
                self.bind(**{name: self._sync_request_activity})
        self._schedule_layout_refresh()

    def _sync_request_activity(self, *_args):
        with self._request_activity_lock:
            request_active = self._request_activity_count > 0
        local_active = any(bool(getattr(self, name, False)) for name in self._REQUEST_BUSY_PROPERTIES)
        active = bool(request_active or local_active)
        self.screen_loading = active
        overlay = getattr(self, "_branded_loading_overlay", None)
        if overlay is not None:
            overlay.active = active

    def _begin_request_activity(self):
        with self._request_activity_lock:
            self._request_activity_count += 1
        if threading.current_thread() is threading.main_thread():
            self._sync_request_activity()
        else:
            Clock.schedule_once(lambda _dt: self._sync_request_activity())

    def _end_request_activity(self):
        with self._request_activity_lock:
            self._request_activity_count = max(0, self._request_activity_count - 1)
        if threading.current_thread() is threading.main_thread():
            self._sync_request_activity()
        else:
            Clock.schedule_once(lambda _dt: self._sync_request_activity())

    def go_back(self):
        return navigate_back(self)

    def on_size(self, *_args):
        if self._is_screen_active():
            self._schedule_layout_refresh()

    def on_parent(self, *_args):
        parent = getattr(self, "parent", None)
        if parent is None:
            self._cancel_layout_refresh()
            self._unbind_window_resize()
        else:
            self._schedule_layout_refresh()
        parent_on_parent = getattr(super(), "on_parent", None)
        if callable(parent_on_parent):
            return parent_on_parent(*_args)

    def _is_screen_active(self) -> bool:
        manager = getattr(self, "manager", None)
        if manager is None:
            return False
        return getattr(manager, "current_screen", None) is self

    def on_touch_down(self, touch):
        if self._is_screen_active() and touch.x <= self.x + dp(24):
            touch.ud[self._SWIPE_BACK_KEY] = (self, touch.x, touch.y)
        return super().on_touch_down(touch)

    def on_touch_move(self, touch):
        origin = touch.ud.get(self._SWIPE_BACK_KEY)
        if origin and origin[0] is self:
            dx = touch.x - origin[1]
            dy = touch.y - origin[2]
            if dx >= dp(82) and dx > abs(dy) * 1.4:
                touch.ud.pop(self._SWIPE_BACK_KEY, None)
                if self._is_screen_active():
                    back = getattr(self, "go_back", None)
                    if callable(back):
                        back()
                        return True
        return super().on_touch_move(touch)

    def on_touch_up(self, touch):
        touch.ud.pop(self._SWIPE_BACK_KEY, None)
        return super().on_touch_up(touch)

    def _on_window_resize(self, *_args):
        if not self._is_screen_active():
            return
        self._schedule_layout_refresh()

    @staticmethod
    def _clamp(value: float, minimum: float, maximum: float) -> float:
        return max(minimum, min(maximum, float(value)))

    def _refresh_responsive_metrics(self) -> None:
        width, height = Window.size
        base_width = 390.0
        base_height = 844.0
        width_ratio = float(width or base_width) / base_width
        height_ratio = float(height or base_height) / base_height
        compact_penalty = 0.92 if width < 360 else 1.0
        layout = self._clamp((width_ratio * 0.68 + height_ratio * 0.32) * compact_penalty, 0.82, 1.12)
        text = self._clamp(layout * (0.98 if width < 360 else 1.0), 0.88, 1.08)
        icon = self._clamp(layout * 1.02, 0.90, 1.10)

        self.layout_scale = layout
        self.text_scale = text
        self.icon_scale = icon
        self.compact_mode = bool(width < 360)
        self.tablet_mode = bool(width >= 700)
        self.quick_action_cols = 2 if width < 360 else 4

    def _refresh_and_apply_layout(self) -> None:
        self._layout_refresh_event = None
        self._refresh_responsive_metrics()
        self._apply_responsive_layout()

    @staticmethod
    def _scroll_content(scroll: ScrollView):
        if not scroll.children:
            return None
        # Kivy's ScrollView keeps a single content child.
        return scroll.children[0]

    def _target_content_width(self, available_width: float) -> float:
        window_width = float(Window.size[0] or available_width or 0.0)
        if window_width >= 1440:
            max_width = dp(self.content_max_width_desktop)
        elif window_width >= 900:
            max_width = dp(self.content_max_width_tablet)
        else:
            max_width = dp(self.content_max_width)
        if available_width <= 0:
            return max_width
        return min(float(available_width), float(max_width))

    def _apply_responsive_layout(self):
        for widget in self.walk(restrict=True):
            if not isinstance(widget, ScrollView):
                continue
            content = self._scroll_content(widget)
            if content is None:
                continue

            available_width = float(widget.width or self.width or Window.size[0] or 0.0)
            target_width = self._target_content_width(available_width)

            try:
                content.size_hint_x = None
                content.width = target_width
                pos_hint = dict(getattr(content, "pos_hint", {}) or {})
                pos_hint["center_x"] = 0.5
                content.pos_hint = pos_hint
            except Exception:
                # Keep UI usable even if a specific widget rejects width hints.
                continue

    def on_leave(self, *_args):
        self._cancel_layout_refresh()
        self._unbind_window_resize()
        parent_on_leave = getattr(super(), "on_leave", None)
        if callable(parent_on_leave):
            return parent_on_leave(*_args)
