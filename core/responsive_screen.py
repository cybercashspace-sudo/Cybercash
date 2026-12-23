from __future__ import annotations

import threading

from kivy.clock import Clock
from kivy.core.window import Window
from kivy.metrics import dp
from kivy.properties import BooleanProperty, NumericProperty
from kivy.uix.scrollview import ScrollView
from kivy.uix.popup import Popup
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.label import MDLabel
from kivymd.uix.screen import MDScreen

from components.refresh_indicator import RefreshIndicator
from core.bottom_nav import BottomNavBar  # noqa: F401
from core.pull_refresh import PullToRefreshMixin
from core.navigation import navigate_back


class BrandedLoadingPopup:
    """Delayed CYBER CASH modal shown only while a visible screen is waiting."""

    def __init__(self):
        content = MDBoxLayout(
            orientation="vertical",
            padding=dp(18),
            spacing=dp(12),
        )
        self._indicator = RefreshIndicator(
            state="loading",
            active=False,
            text="Please wait...",
            loading_text="Please wait...",
            show_text=True,
        )
        detail = MDLabel(
            text="Processing your request securely.",
            halign="center",
            theme_text_color="Custom",
            text_color=(0.70, 0.74, 0.80, 1),
            font_size="12sp",
            size_hint_y=None,
            height=dp(22),
        )
        content.add_widget(self._indicator)
        content.add_widget(detail)
        self._popup = Popup(
            title="CYBER CASH",
            content=content,
            size_hint=(0.84, None),
            height=dp(154),
            auto_dismiss=False,
            separator_color=(0.94, 0.79, 0.46, 1),
            title_color=(0.94, 0.79, 0.46, 1),
            title_size="17sp",
            background_color=(0.08, 0.10, 0.14, 0.98),
        )
        self._active = False
        self._popup_open = False
        self._open_event = None
        self._popup.bind(on_dismiss=self._on_popup_dismiss)

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        if self._active:
            if self._open_event is None and not self._popup_open:
                self._open_event = Clock.schedule_once(self._open, 0.18)
            return

        event = self._open_event
        self._open_event = None
        if event is not None:
            event.cancel()
        self._indicator.active = False
        if self._popup_open:
            try:
                self._popup.dismiss()
            except Exception:
                self._popup_open = False

    def _open(self, *_args) -> None:
        self._open_event = None
        if not self._active or self._popup_open:
            return
        self._indicator.active = True
        self._popup_open = True
        try:
            self._popup.open()
        except Exception:
            self._popup_open = False
            self._indicator.active = False

    def _on_popup_dismiss(self, *_args) -> None:
        self._popup_open = False
        self._indicator.active = False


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
        "loading", "processing", "submitting", "is_submitting", "registering",
        "request_busy", "request_in_flight", "_request_inflight", "is_loading", "_is_loading",
        "_loading", "loading_data", "refreshing", "is_refreshing", "saving", "uploading",
        "deposit_busy", "transfer_busy", "escrow_busy", "loan_refresh_busy", "loan_submit_busy",
        "repayment_busy", "card_refresh_busy", "card_request_busy", "card_action_busy",
        "email_change_loading", "dashboard_syncing", "_dashboard_loading", "_binance_loading",
        "_btc_quote_loading", "_loading_btc", "_loading_settings", "_saving_settings",
        "_loading_disputes", "_action_busy", "_transactions_loading", "_api_keys_busy",
        "_purchase_in_flight", "_afa_registration_in_flight", "_checker_request_in_flight",
        "_update_check_in_flight", "_registering", "_verifying", "_resending", "_info_busy",
        "investment_busy", "_investment_busy", "active_load_busy", "payout_busy", "_payout_busy",
        "_wallet_load_in_progress", "_investment_history_load_in_progress", "_wallet_loading",
        "_fee_loading", "_transfer_submitting", "review_busy", "_market_loading",
    )

    def __init__(self, **kwargs):
        self._layout_refresh_event = None
        self._window_bound = False
        self._request_activity_count = 0
        self._request_activity_lock = threading.RLock()
        self._request_activity_poll_event = None
        super().__init__(**kwargs)
        # ScreenManager retains visited screens for fast navigation. Keep the
        # global Window binding active only while this screen is on-screen.
        self.bind(
            on_pre_enter=self._on_screen_pre_enter,
            on_enter=self._on_screen_enter,
            on_leave=self._on_screen_leave,
        )
        self._refresh_responsive_metrics()
        self._branded_loading_popup = BrandedLoadingPopup()
        self._schedule_layout_refresh()

    def _on_screen_pre_enter(self, *_args) -> None:
        self._bind_window_resize()
        self._schedule_layout_refresh()

    def _on_screen_enter(self, *_args) -> None:
        self._sync_request_activity()
        if self._request_activity_poll_event is None:
            # Some legacy request flags are ordinary Python attributes, not
            # Kivy Properties. Poll only the visible screen so those flags also
            # drive the same branded popup without permanent app-wide timers.
            self._request_activity_poll_event = Clock.schedule_interval(
                self._poll_request_activity, 0.12
            )

    def _poll_request_activity(self, *_args):
        if not self._is_screen_active():
            self._request_activity_poll_event = None
            return False
        self._sync_request_activity()
        return True

    def _on_screen_leave(self, *_args) -> None:
        poll_event = self._request_activity_poll_event
        self._request_activity_poll_event = None
        if poll_event is not None:
            poll_event.cancel()
        self._branded_loading_popup.set_active(False)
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
        popup = getattr(self, "_branded_loading_popup", None)
        if popup is not None:
            popup.set_active(active and self._is_screen_active())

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
        self._branded_loading_popup.set_active(False)
        self._cancel_layout_refresh()
        self._unbind_window_resize()
        parent_on_leave = getattr(super(), "on_leave", None)
        if callable(parent_on_leave):
            return parent_on_leave(*_args)

