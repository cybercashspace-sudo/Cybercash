from __future__ import annotations

from threading import Thread
from urllib.parse import urlsplit

from kivy.clock import Clock
from kivy.core.clipboard import Clipboard
from kivy.lang import Builder
from kivy.metrics import dp
from kivy.properties import StringProperty
from kivy.uix.button import Button
from kivy.uix.popup import Popup
from kivy.uix.scrollview import ScrollView
from kivy.uix.textinput import TextInput
from kivymd.app import MDApp
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.label import MDLabel
from api.client import api_client
from core.app_updates import installed_app_version

from core.screen_actions import ActionScreen
from core.navigation import navigate

KV = """
#:import dp kivy.metrics.dp
#:import sp kivy.metrics.sp
#:set BG (0.03, 0.04, 0.06, 1)
#:set SURFACE (0.08, 0.10, 0.14, 0.95)
#:set SURFACE_SOFT (0.12, 0.14, 0.18, 0.95)
#:set GREEN_CARD (0.12, 0.24, 0.18, 0.98)
#:set GREEN_CARD_SOFT (0.09, 0.17, 0.13, 0.92)
#:set GOLD (0.94, 0.79, 0.46, 1)
#:set TEXT_MAIN (0.95, 0.95, 0.95, 1)
#:set TEXT_SUB (0.74, 0.76, 0.80, 1)

<AdminDashboardScreen>:
    MDBoxLayout:
        orientation: "vertical"

        canvas.before:
            Color:
                rgba: app.ui_background
            Rectangle:
                pos: self.pos
                size: self.size

        PullRefreshScrollView:
            root_layout: root
            refresh_callback: root.pull_to_refresh
            spinner_color: app.gold
            circle_color: app.ui_background
            do_scroll_x: False
            bar_width: 0

            MDBoxLayout:
                orientation: "vertical"
                adaptive_height: True
                spacing: dp(12 * root.layout_scale)
                padding: [dp(16 * root.layout_scale), dp(18 * root.layout_scale), dp(16 * root.layout_scale), dp(18 * root.layout_scale)]

                MDLabel:
                    text: "ADMIN DASHBOARD"
                    halign: "center"
                    theme_text_color: "Custom"
                    text_color: app.gold
                    font_style: "Title"
                    font_size: sp(22 * root.text_scale)
                    bold: True
                    adaptive_height: True

                MDBoxLayout:
                    adaptive_height: True
                    spacing: dp(10 * root.layout_scale)

                    MDCard:
                        radius: [dp(18 * root.layout_scale)]
                        md_bg_color: app.ui_surface
                        elevation: 0
                        ripple_behavior: True
                        padding: [dp(12 * root.layout_scale), dp(10 * root.layout_scale)]
                        size_hint_y: None
                        height: dp(56 * root.layout_scale)
                        on_release: root.open_admin_profile()

                        MDBoxLayout:
                            spacing: dp(8 * root.layout_scale)
                            MDIconButton:
                                icon: "shield-account"
                                theme_text_color: "Custom"
                                text_color: app.gold
                                disabled: True
                            MDLabel:
                                text: "Admin Profile"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                bold: True
                                valign: "center"

                    MDCard:
                        radius: [dp(18 * root.layout_scale)]
                        md_bg_color: app.ui_surface
                        elevation: 0
                        ripple_behavior: True
                        padding: [dp(12 * root.layout_scale), dp(10 * root.layout_scale)]
                        size_hint_y: None
                        height: dp(56 * root.layout_scale)
                        on_release: root.open_admin_notifications()

                        MDBoxLayout:
                            spacing: dp(8 * root.layout_scale)
                            MDIconButton:
                                icon: "bell-ring-outline"
                                theme_text_color: "Custom"
                                text_color: app.gold
                                disabled: True
                            MDLabel:
                                text: "Notifications"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                bold: True
                                valign: "center"

                MDCard:
                    radius: [dp(20 * root.layout_scale)]
                    size_hint_y: None
                    height: dp(126 * root.layout_scale)
                    md_bg_color: app.ui_glass
                    elevation: 0
                    padding: [dp(14 * root.layout_scale)] * 4

                    MDBoxLayout:
                        orientation: "vertical"
                        spacing: dp(6 * root.layout_scale)

                        MDLabel:
                            text: "Total Platform Balance"
                            theme_text_color: "Custom"
                            text_color: app.ui_text_primary
                            adaptive_height: True

                        MDLabel:
                            text: root.platform_balance_text
                            theme_text_color: "Custom"
                            text_color: app.gold
                            font_style: "Title"
                            font_size: sp(28 * root.text_scale)
                            bold: True
                            adaptive_height: True

                        MDLabel:
                            text: "System liquidity (GHS wallets + escrow + investments)"
                            theme_text_color: "Custom"
                            text_color: app.ui_text_secondary
                            font_size: sp(12 * root.text_scale)
                            adaptive_height: True

                MDGridLayout:
                    cols: 2
                    adaptive_height: True
                    row_default_height: dp(92 * root.layout_scale)
                    row_force_default: True
                    spacing: dp(10 * root.layout_scale)

                    MDCard:
                        md_bg_color: app.ui_surface_soft
                        radius: [dp(16 * root.layout_scale)]
                        elevation: 0
                        padding: [dp(12 * root.layout_scale)] * 4
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: dp(4 * root.layout_scale)
                            MDLabel:
                                text: "Total Users"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_secondary
                            MDLabel:
                                text: root.total_users_text
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                font_style: "Title"
                                bold: True

                    MDCard:
                        md_bg_color: app.ui_surface_soft
                        radius: [dp(16 * root.layout_scale)]
                        elevation: 0
                        padding: [dp(12 * root.layout_scale)] * 4
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: dp(4 * root.layout_scale)
                            MDLabel:
                                text: "Total Agents"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_secondary
                            MDLabel:
                                text: root.total_agents_text
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                font_style: "Title"
                                bold: True

                    MDCard:
                        md_bg_color: app.ui_surface_soft
                        radius: [dp(16 * root.layout_scale)]
                        elevation: 0
                        padding: [dp(12 * root.layout_scale)] * 4
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: dp(4 * root.layout_scale)
                            MDLabel:
                                text: "Active Agents"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_secondary
                            MDLabel:
                                text: root.active_agents_text
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                font_style: "Title"
                                bold: True

                    MDCard:
                        md_bg_color: app.ui_surface_soft
                        radius: [dp(16 * root.layout_scale)]
                        elevation: 0
                        padding: [dp(12 * root.layout_scale)] * 4
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: dp(4 * root.layout_scale)
                            MDLabel:
                                text: "Total Deposits"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_secondary
                            MDLabel:
                                text: root.total_deposits_text
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                font_style: "Title"
                                bold: True

                    MDCard:
                        md_bg_color: app.ui_surface_soft
                        radius: [dp(16 * root.layout_scale)]
                        elevation: 0
                        padding: [dp(12 * root.layout_scale)] * 4
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: dp(4 * root.layout_scale)
                            MDLabel:
                                text: "Admin Revenue"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_secondary
                            MDLabel:
                                text: root.revenue_text
                                theme_text_color: "Custom"
                                text_color: app.gold
                                font_style: "Title"
                                bold: True

                    MDCard:
                        md_bg_color: app.ui_surface_soft
                        radius: [dp(16 * root.layout_scale)]
                        elevation: 0
                        padding: [dp(12 * root.layout_scale)] * 4
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: dp(4 * root.layout_scale)
                            MDLabel:
                                text: "Withdrawals"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_secondary
                            MDLabel:
                                text: root.withdrawals_text
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                font_style: "Title"
                                bold: True

                    MDCard:
                        md_bg_color: app.ui_surface_soft
                        radius: [dp(16 * root.layout_scale)]
                        elevation: 0
                        padding: [dp(12 * root.layout_scale)] * 4
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: dp(4 * root.layout_scale)
                            MDLabel:
                                text: "BTC Volume"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_secondary
                            MDLabel:
                                text: root.btc_volume_text
                                theme_text_color: "Custom"
                                text_color: app.gold
                                font_style: "Title"
                                bold: True

                MDCard:
                    radius: [dp(20 * root.layout_scale)]
                    md_bg_color: app.ui_surface
                    elevation: 0
                    padding: [dp(14 * root.layout_scale)] * 4
                    adaptive_height: True

                    MDBoxLayout:
                        orientation: "vertical"
                        spacing: dp(6 * root.layout_scale)
                        adaptive_height: True

                        MDBoxLayout:
                            adaptive_height: True
                            spacing: dp(10 * root.layout_scale)

                            MDLabel:
                                text: "Binance BTC Wallet"
                                theme_text_color: "Custom"
                                text_color: app.gold
                                font_style: "Title"
                                font_size: sp(16 * root.text_scale)
                                bold: True
                                adaptive_height: True

                            Widget:

                            MDTextButton:
                                text: "Copy Address"
                                theme_text_color: "Custom"
                                text_color: app.gold
                                on_release: root.copy_binance_btc_address()

                        MDLabel:
                            text: root.binance_btc_status_text
                            theme_text_color: "Custom"
                            text_color: app.ui_text_secondary
                            font_size: sp(11.5 * root.text_scale)
                            adaptive_height: True

                        MDLabel:
                            text: root.binance_btc_balance_text
                            theme_text_color: "Custom"
                            text_color: app.ui_text_primary
                            font_style: "Title"
                            font_size: sp(22 * root.text_scale)
                            bold: True
                            adaptive_height: True

                        MDLabel:
                            text: root.binance_btc_price_text + "  |  " + root.binance_btc_ghs_value_text
                            theme_text_color: "Custom"
                            text_color: app.ui_text_secondary
                            font_size: sp(12 * root.text_scale)
                            adaptive_height: True

                        MDLabel:
                            text: root.binance_btc_address_text
                            text_size: self.width, None
                            halign: "left"
                            theme_text_color: "Custom"
                            text_color: app.ui_text_primary
                            font_size: sp(11.5 * root.text_scale)
                            adaptive_height: True

                MDLabel:
                    text: "Quick Admin Actions"
                    theme_text_color: "Custom"
                    text_color: app.gold
                    font_style: "Title"
                    font_size: sp(18 * root.text_scale)
                    bold: True
                    adaptive_height: True

                MDGridLayout:
                    cols: 2
                    adaptive_height: True
                    row_default_height: dp(118 * root.layout_scale)
                    row_force_default: True
                    spacing: dp(10 * root.layout_scale)

                    MDCard:
                        radius: [dp(16 * root.layout_scale)]
                        md_bg_color: app.ui_surface_soft
                        elevation: 0
                        ripple_behavior: True
                        padding: [dp(8 * root.layout_scale)] * 4
                        on_release: root.open_withdrawals()
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: dp(2 * root.layout_scale)
                            MDIconButton:
                                icon: "cash-refund"
                                theme_text_color: "Custom"
                                text_color: app.gold
                                pos_hint: {"center_x": 0.5}
                                disabled: True
                            MDLabel:
                                text: "Approve\\nWithdrawals"
                                halign: "center"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                bold: True

                    MDCard:
                        radius: [dp(16 * root.layout_scale)]
                        md_bg_color: app.ui_surface_soft
                        elevation: 0
                        ripple_behavior: True
                        padding: [dp(8 * root.layout_scale)] * 4
                        on_release: root.open_app_update_manager()
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: dp(2 * root.layout_scale)
                            MDIconButton:
                                icon: "cellphone-arrow-down"
                                theme_text_color: "Custom"
                                text_color: app.gold
                                pos_hint: {"center_x": 0.5}
                                disabled: True
                            MDLabel:
                                text: "Publish App\\nUpdate"
                                halign: "center"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                bold: True

                    MDCard:
                        radius: [dp(16 * root.layout_scale)]
                        md_bg_color: app.ui_surface_soft
                        elevation: 0
                        ripple_behavior: True
                        padding: [dp(8 * root.layout_scale)] * 4
                        on_release: root.open_agent_approvals()
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: dp(2 * root.layout_scale)
                            MDIconButton:
                                icon: "account-check"
                                theme_text_color: "Custom"
                                text_color: app.gold
                                pos_hint: {"center_x": 0.5}
                                disabled: True
                            MDLabel:
                                text: "Agent\\nApprovals"
                                halign: "center"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                bold: True

                    MDCard:
                        radius: [dp(16 * root.layout_scale)]
                        md_bg_color: app.ui_surface_soft
                        elevation: 0
                        ripple_behavior: True
                        padding: [dp(8 * root.layout_scale)] * 4
                        on_release: root.open_agents()
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: dp(2 * root.layout_scale)
                            MDIconButton:
                                icon: "account-tie"
                                theme_text_color: "Custom"
                                text_color: app.gold
                                pos_hint: {"center_x": 0.5}
                                disabled: True
                            MDLabel:
                                text: "Manage\\nAgents"
                                halign: "center"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                bold: True

                    MDCard:
                        radius: [dp(16 * root.layout_scale)]
                        md_bg_color: app.ui_surface_soft
                        elevation: 0
                        ripple_behavior: True
                        padding: [dp(8 * root.layout_scale)] * 4
                        on_release: root.open_users()
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: dp(2 * root.layout_scale)
                            MDIconButton:
                                icon: "account-group"
                                theme_text_color: "Custom"
                                text_color: app.gold
                                pos_hint: {"center_x": 0.5}
                                disabled: True
                            MDLabel:
                                text: "Manage\\nUsers"
                                halign: "center"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                bold: True

                    MDCard:
                        radius: [dp(16 * root.layout_scale)]
                        md_bg_color: app.ui_surface_soft
                        elevation: 0
                        ripple_behavior: True
                        padding: [dp(8 * root.layout_scale)] * 4
                        on_release: root.open_transactions()
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: dp(2 * root.layout_scale)
                            MDIconButton:
                                icon: "swap-horizontal"
                                theme_text_color: "Custom"
                                text_color: app.gold
                                pos_hint: {"center_x": 0.5}
                                disabled: True
                            MDLabel:
                                text: "Transaction\\nMonitor"
                                halign: "center"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                bold: True

                    MDCard:
                        radius: [dp(16 * root.layout_scale)]
                        md_bg_color: app.ui_surface_soft
                        elevation: 0
                        ripple_behavior: True
                        padding: [dp(8 * root.layout_scale)] * 4
                        on_release: root.open_revenue()
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: dp(2 * root.layout_scale)
                            MDIconButton:
                                icon: "chart-line"
                                theme_text_color: "Custom"
                                text_color: app.gold
                                pos_hint: {"center_x": 0.5}
                                disabled: True
                            MDLabel:
                                text: "Revenue\\nAnalytics"
                                halign: "center"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                bold: True

                    MDCard:
                        radius: [dp(16 * root.layout_scale)]
                        md_bg_color: app.ui_surface_soft
                        elevation: 0
                        ripple_behavior: True
                        padding: [dp(8 * root.layout_scale)] * 4
                        on_release: root.open_fraud_alerts()
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: dp(2 * root.layout_scale)
                            MDIconButton:
                                icon: "shield-alert-outline"
                                theme_text_color: "Custom"
                                text_color: app.gold
                                pos_hint: {"center_x": 0.5}
                                disabled: True
                            MDLabel:
                                text: "Fraud\\nAlerts"
                                halign: "center"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                bold: True

                    MDCard:
                        radius: [dp(16 * root.layout_scale)]
                        md_bg_color: app.ui_surface_soft
                        elevation: 0
                        ripple_behavior: True
                        padding: [dp(8 * root.layout_scale)] * 4
                        on_release: root.open_escrow_disputes()
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: dp(2 * root.layout_scale)
                            MDIconButton:
                                icon: "handshake-outline"
                                theme_text_color: "Custom"
                                text_color: app.gold
                                pos_hint: {"center_x": 0.5}
                                disabled: True
                            MDLabel:
                                text: "Escrow\\nDisputes"
                                halign: "center"
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                bold: True

                MDLabel:
                    text: "Platform Activity"
                    theme_text_color: "Custom"
                    text_color: app.gold
                    font_style: "Title"
                    font_size: sp(18 * root.text_scale)
                    bold: True
                    adaptive_height: True

                MDCard:
                    radius: [dp(18 * root.layout_scale)]
                    md_bg_color: app.ui_surface
                    elevation: 0
                    padding: [dp(12 * root.layout_scale)] * 4
                    adaptive_height: True

                    MDBoxLayout:
                        id: activity_list
                        orientation: "vertical"
                        adaptive_height: True
                        spacing: dp(6 * root.layout_scale)

                MDLabel:
                    text: root.feedback_text
                    theme_text_color: "Custom"
                    text_color: root.feedback_color
                    adaptive_height: True

                Widget:
                    size_hint_y: None
                    height: dp(8 * root.layout_scale)

        BottomNavBar:
            nav_variant: "admin"
            active_target: "admin_dashboard"
            layout_scale: root.layout_scale
            text_scale: root.text_scale
            icon_scale: root.icon_scale
            bar_color: app.ui_surface
            active_color: app.gold
            inactive_color: app.ui_text_secondary
"""


class AdminDashboardScreen(ActionScreen):
    platform_balance_text = StringProperty("GHS 0.00")
    total_users_text = StringProperty("0")
    total_agents_text = StringProperty("0")
    active_agents_text = StringProperty("0")
    total_deposits_text = StringProperty("GHS 0.00")
    revenue_text = StringProperty("GHS 0.00")
    withdrawals_text = StringProperty("GHS 0.00")
    btc_volume_text = StringProperty("0.00 BTC")

    binance_btc_status_text = StringProperty("Checking Binance connection...")
    binance_btc_balance_text = StringProperty("BTC 0.0000")
    binance_btc_price_text = StringProperty("BTC/USDT $0.00")
    binance_btc_ghs_value_text = StringProperty("~ GHS 0.00")
    binance_btc_address_text = StringProperty("Address: --")
    binance_btc_address_message = StringProperty("BTC address is loading. Please wait and try again.")

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._refresh_event = None
        self._binance_refresh_event = None
        self._binance_btc_address_raw = ""
        self._active = False
        self._screen_generation = 0
        self._dashboard_loading = False
        self._binance_loading = False
        self._app_update_popup = None
        self._app_update_publishing = False

    def on_pre_enter(self):
        app = MDApp.get_running_app()
        consume_entry = getattr(app, "consume_admin_dashboard_entry", None)
        if not callable(consume_entry) or not consume_entry():
            if app is not None and hasattr(app, "go_to_screen"):
                app.go_to_screen("home" if getattr(app, "access_token", "") else "login", fallback="login")
            elif self.manager:
                self.manager.current = "login"
            return

        self._active = True
        self._screen_generation += 1
        self.load_dashboard()
        if self._refresh_event is None:
            self._refresh_event = Clock.schedule_interval(lambda _dt: self.load_dashboard(silent=True), 30)
        self.refresh_binance_btc(silent=True)
        if self._binance_refresh_event is None:
            self._binance_refresh_event = Clock.schedule_interval(
                lambda _dt: self.refresh_binance_btc(silent=True),
                10,
            )

    def on_pre_leave(self):
        self._active = False
        self._screen_generation += 1
        if self._refresh_event is not None:
            try:
                self._refresh_event.cancel()
            except Exception:
                pass
            self._refresh_event = None

        if self._binance_refresh_event is not None:
            try:
                self._binance_refresh_event.cancel()
            except Exception:
                pass
            self._binance_refresh_event = None

        if self._app_update_popup is not None:
            try:
                self._app_update_popup.dismiss()
            except Exception:
                pass
            self._app_update_popup = None

    @staticmethod
    def _format_ghs(value: object) -> str:
        try:
            amount = float(value or 0.0)
        except Exception:
            amount = 0.0
        return f"GHS {amount:,.2f}"

    @staticmethod
    def _format_btc(value: object) -> str:
        try:
            amount = float(value or 0.0)
        except Exception:
            amount = 0.0
        return f"{amount:,.4f} BTC"

    def _goto(self, screen_name: str, *, title: str = "Admin Tools") -> None:
        manager = self.manager
        if not manager or not manager.has_screen(screen_name):
            self._show_popup(title, f"Screen '{screen_name}' is not available in this build.")
            return
        app = MDApp.get_running_app()
        if app is not None and hasattr(app, "go_to_screen"):
            app.go_to_screen(screen_name, fallback="admin_dashboard", transition_style="fade")
            return
        navigate(manager, screen_name, fallback="admin_dashboard", transition_style="fade")

    def load_dashboard(self, *, silent: bool = False):
        if not self._active or self._dashboard_loading:
            return
        if not silent:
            self._set_feedback("Loading admin metrics...", "info")

        self._dashboard_loading = True
        generation = self._screen_generation
        try:
            Thread(target=self._load_dashboard_worker, args=(generation, silent), daemon=True).start()
        except Exception:
            self._dashboard_loading = False
            message = "Admin dashboard is temporarily unavailable. Please try again."
            self._set_feedback(message, "warning")
            if not silent:
                self._show_popup("Admin Dashboard", message)

    def _load_dashboard_worker(self, generation: int, silent: bool) -> None:
        try:
            ok, payload = self._request("GET", "/admin/dashboard")
        except Exception:
            ok, payload = False, {"detail": "Unable to load admin dashboard. Check your connection and try again."}
        Clock.schedule_once(
            lambda _dt, result=ok, data=payload, gen=generation, quiet=silent:
            self._apply_dashboard_response(result, data, gen, quiet)
        )

    def _apply_dashboard_response(self, ok: bool, payload: object, generation: int, silent: bool) -> None:
        if generation != self._screen_generation or not self._active:
            self._dashboard_loading = False
            if self._active:
                Clock.schedule_once(lambda _dt: self.load_dashboard(silent=True), 0)
            return

        self._dashboard_loading = False
        if not ok or not isinstance(payload, dict):
            detail = self._extract_detail(payload) or "Unable to load admin dashboard."
            self._set_feedback(detail, "warning" if silent else "error")
            if not silent:
                self._show_popup("Admin Dashboard", detail)
                self.go_back()
            return

        self.platform_balance_text = self._format_ghs(payload.get("platform_balance", 0.0))
        self.total_users_text = f"{int(payload.get('users', 0) or 0):,}"
        self.total_agents_text = f"{int(payload.get('agents', 0) or 0):,}"
        self.active_agents_text = f"{int(payload.get('active_agents', 0) or 0):,}"
        self.total_deposits_text = self._format_ghs(payload.get("total_deposits", 0.0))
        self.revenue_text = self._format_ghs(payload.get("revenue", 0.0))
        self.withdrawals_text = self._format_ghs(payload.get("withdrawals", 0.0))
        self.btc_volume_text = self._format_btc(payload.get("btc_volume", 0.0))

        activity_container = self.ids.activity_list
        activity_container.clear_widgets()
        activity = payload.get("activity", [])
        if isinstance(activity, list) and activity:
            for item in activity[:6]:
                label = str((item or {}).get("label", "") or "").strip() or "Activity"
                amount = (item or {}).get("amount", 0.0)
                row = MDBoxLayout(orientation="horizontal", size_hint_y=None, height=dp(26 * float(self.layout_scale or 1.0)))
                row.add_widget(
                    MDLabel(
                        text=f"\u2022 {label}",
                        theme_text_color="Custom",
                        text_color=[0.74, 0.76, 0.80, 1],
                        halign="left",
                    )
                )
                row.add_widget(
                    MDLabel(
                        text=self._format_ghs(amount),
                        theme_text_color="Custom",
                        text_color=[0.94, 0.79, 0.46, 1],
                        halign="right",
                        size_hint_x=None,
                        width=dp(130 * float(self.layout_scale or 1.0)),
                    )
                )
                activity_container.add_widget(row)
        else:
            activity_container.add_widget(
                MDLabel(
                    text="No recent activity yet.",
                    theme_text_color="Custom",
                    text_color=[0.74, 0.76, 0.80, 1],
                    halign="center",
                    adaptive_height=True,
                )
            )

        if not silent:
            self._set_feedback("Admin dashboard refreshed.", "success")

    def refresh_binance_btc(self, *, silent: bool = False) -> None:
        if not self._active or self._binance_loading:
            return
        self._binance_loading = True
        generation = self._screen_generation
        try:
            Thread(target=self._refresh_binance_worker, args=(generation, silent), daemon=True).start()
        except Exception:
            self._binance_loading = False
            message = "Unable to refresh BTC data right now. Please try again."
            self.binance_btc_status_text = message
            if not silent:
                self._show_popup("BTC Data", message)

    def _refresh_binance_worker(self, generation: int, silent: bool) -> None:
        try:
            ok, payload = self._request("GET", "/admin/binance/btc/dashboard")
        except Exception:
            ok, payload = False, {"detail": "Unable to refresh Binance BTC data."}
        Clock.schedule_once(
            lambda _dt, result=ok, data=payload, gen=generation, quiet=silent:
            self._apply_binance_response(result, data, gen, quiet)
        )

    def _apply_binance_response(self, ok: bool, payload: object, generation: int, silent: bool) -> None:
        if generation != self._screen_generation or not self._active:
            self._binance_loading = False
            if self._active:
                Clock.schedule_once(lambda _dt: self.refresh_binance_btc(silent=True), 0)
            return

        self._binance_loading = False
        if not ok or not isinstance(payload, dict):
            detail = "Unable to refresh Binance BTC data. Check the connection and try again."
            self._binance_btc_address_raw = ""
            self.binance_btc_status_text = detail
            self.binance_btc_address_text = "BTC deposit address unavailable."
            self.binance_btc_address_message = detail
            if not silent:
                self._set_feedback(detail, "warning")
            return

        configured = bool(payload.get("configured"))
        btc_balance = float(payload.get("btc_balance", 0.0) or 0.0)
        btc_locked = float(payload.get("btc_locked", 0.0) or 0.0)
        usd_price = float(payload.get("usd_price", 0.0) or 0.0)
        ghs_value = float(payload.get("ghs_value", 0.0) or 0.0)
        address = str(payload.get("address") or "").strip()
        address_status = str(payload.get("address_status") or ("ready" if address else "missing"))
        address_message = str(payload.get("address_message") or "BTC deposit address is unavailable. Refresh and try again.")
        balance_available = bool(payload.get("balance_available", configured))
        price_available = bool(payload.get("price_available", True))
        deposit_network = str(payload.get("network") or "BTC").strip() or "BTC"
        updated_at = str(payload.get("updated_at") or "").strip()

        self._binance_btc_address_raw = address
        if not configured:
            self.binance_btc_status_text = "Connect Binance in the backend's private Render settings."
        elif address_status == "error" or not balance_available:
            self.binance_btc_status_text = "Binance connected; BTC address lookup needs attention."
        elif not price_available:
            self.binance_btc_status_text = "Binance account connected; live BTC price is unavailable."
        else:
            refreshed = f"Updated {updated_at}" if updated_at else "Updated recently"
            self.binance_btc_status_text = f"Binance connected. {refreshed}"

        self.binance_btc_balance_text = (
            f"BTC {btc_balance:,.6f} (locked {btc_locked:,.6f})"
            if balance_available
            else "BTC balance unavailable. Check API read permission."
        )
        self.binance_btc_price_text = f"BTC/USDT ${usd_price:,.2f}" if price_available else "BTC/USDT price unavailable"
        self.binance_btc_ghs_value_text = (
            f"~ GHS {ghs_value:,.2f}"
            if balance_available and price_available
            else "~ GHS --"
        )
        self.binance_btc_address_text = (
            f"Address ({deposit_network}): {address}"
            if address
            else address_message
        )
        self.binance_btc_address_message = address_message

    def copy_binance_btc_address(self) -> None:
        address = str(getattr(self, "_binance_btc_address_raw", "") or "").strip()
        if not address:
            self._set_feedback(self.binance_btc_address_message, "warning")
            return
        Clipboard.copy(address)
        self._set_feedback("Binance BTC address copied.", "success")

    @staticmethod
    def _release_text_field(hint: str, *, multiline: bool = False) -> TextInput:
        return TextInput(
            hint_text=hint,
            multiline=multiline,
            size_hint_y=None,
            height=dp(54 if not multiline else 118),
            padding=[dp(12), dp(12), dp(12), dp(8)],
            foreground_color=(0.95, 0.95, 0.95, 1),
            hint_text_color=(0.68, 0.70, 0.74, 1),
            cursor_color=(0.94, 0.79, 0.46, 1),
            background_color=(0.11, 0.13, 0.17, 1),
            background_normal="",
            background_active="",
            font_size="15sp",
        )

    def open_app_update_manager(self) -> None:
        if self._app_update_popup is not None:
            return

        form = MDBoxLayout(
            orientation="vertical",
            spacing=dp(10),
            padding=[dp(14), dp(12), dp(14), dp(12)],
            size_hint_y=None,
            height=dp(520),
        )
        guidance = MDLabel(
            text="Version and build are read from this installed APK. Publish its signed APK link using the same signing key.",
            theme_text_color="Custom",
            text_color=(0.80, 0.82, 0.86, 1),
            halign="left",
            valign="middle",
            size_hint_y=None,
            height=dp(52),
            font_size="13sp",
        )
        guidance.bind(width=lambda widget, width: setattr(widget, "text_size", (width, None)))
        form.add_widget(guidance)
        detected_version, detected_build = installed_app_version()
        version = self._release_text_field("Version detected from this APK")
        version.text = detected_version
        version.readonly = True
        build = self._release_text_field("Android build detected from this APK")
        build.text = str(detected_build)
        build.readonly = True
        apk_url = self._release_text_field("HTTPS link to this signed APK")
        notes = self._release_text_field("What's new? (optional)", multiline=True)
        for field in (version, build, apk_url, notes):
            form.add_widget(field)

        status = MDLabel(
            text="",
            theme_text_color="Custom",
            text_color=(1.0, 0.67, 0.58, 1),
            halign="left",
            valign="middle",
            size_hint_y=None,
            height=dp(54),
            font_size="12sp",
        )
        status.bind(width=lambda widget, width: setattr(widget, "text_size", (width, None)))
        form.add_widget(status)

        actions = MDBoxLayout(orientation="horizontal", spacing=dp(10), size_hint_y=None, height=dp(46))
        cancel = Button(
            text="Cancel", size_hint_x=1, background_normal="",
            background_color=(0.20, 0.23, 0.28, 1), color=(0.95, 0.95, 0.95, 1),
        )
        publish = Button(
            text="Publish update", size_hint_x=1, background_normal="",
            background_color=(0.94, 0.79, 0.46, 1), color=(0.10, 0.10, 0.10, 1), bold=True,
        )
        actions.add_widget(cancel)
        actions.add_widget(publish)
        form.add_widget(actions)

        scroll = ScrollView(do_scroll_x=False, bar_width=dp(3))
        scroll.add_widget(form)
        popup = Popup(
            title="App Update",
            content=scroll,
            size_hint=(0.94, 0.86),
            auto_dismiss=True,
            separator_color=(0.94, 0.79, 0.46, 1),
            background_color=(0.08, 0.10, 0.14, 0.98),
        )
        self._app_update_popup = popup
        popup.bind(on_dismiss=lambda *_: setattr(self, "_app_update_popup", None))
        cancel.bind(on_release=lambda *_: popup.dismiss())
        publish.bind(on_release=lambda *_: self._publish_app_update(
            popup, publish, status, version, build, apk_url, notes
        ))
        popup.open()

    def _publish_app_update(self, popup, button, status, version, build, apk_url, notes) -> None:
        if self._app_update_publishing:
            return

        version_value = str(version.text or "").strip()
        build_value = str(build.text or "").strip()
        url_value = str(apk_url.text or "").strip()
        try:
            build_number = int(build_value)
        except (TypeError, ValueError):
            status.text = "Enter a whole-number build number greater than zero."
            return
        try:
            parsed_url = urlsplit(url_value)
            _ = parsed_url.port
        except ValueError:
            parsed_url = None
        if not version_value or len(version_value) > 32:
            status.text = "Enter the APK version, such as 1.0.1."
            return
        if build_number < 1:
            status.text = "The build number must be greater than zero."
            return
        if not parsed_url or parsed_url.scheme.lower() != "https" or not parsed_url.hostname:
            status.text = "Use a valid HTTPS link to the signed APK."
            return

        token_headers = self._auth_headers()
        if not token_headers:
            status.text = "Please sign in again before publishing an update."
            return
        payload = {
            "version": version_value,
            "build_number": build_number,
            "apk_url": url_value,
            "release_notes": str(notes.text or "").strip()[:1200],
        }
        self._app_update_publishing = True
        self._begin_request_activity()
        button.disabled = True
        button.text = "Publishing..."

        def worker():
            try:
                result = api_client.request(
                    "PUT", "/app-updates/admin/publish", payload=payload,
                    headers=token_headers, timeout=(4, 10), failover=False,
                )
                ok = bool(result.get("ok"))
                data = result.get("data", {})
            except Exception:
                ok, data = False, {"detail": "The update could not be published. Check the connection and try again."}
            Clock.schedule_once(lambda _dt: self._complete_app_update_publish(
                popup, button, status, ok, data
            ), 0)

        try:
            Thread(target=worker, daemon=True).start()
        except Exception:
            self._end_request_activity()
            self._app_update_publishing = False
            button.disabled = False
            button.text = "Publish update"
            status.text = "The update could not be published. Please try again."

    def _complete_app_update_publish(self, popup, button, status, ok: bool, payload: object) -> None:
        self._end_request_activity()
        self._app_update_publishing = False
        if self._app_update_popup is not popup:
            return
        if not ok or not isinstance(payload, dict):
            detail = self._extract_detail(payload) or "The update could not be published. Please try again."
            status.text = str(detail)[:180]
            button.disabled = False
            button.text = "Publish update"
            return
        popup.dismiss()
        release = payload.get("release") if isinstance(payload.get("release"), dict) else {}
        version = str(release.get("version") or "").strip()
        self._show_popup(
            "Update published",
            f"Version {version or 'new'} is now available. Users will be prompted the next time they open the app, or while their dashboard is active.",
        )

    def open_admin_profile(self):
        self._show_popup("Admin Profile", "Admin tools are restricted to accounts with role='admin'.")

    def open_admin_notifications(self):
        self._show_popup("Notifications", "No notifications configured yet.")

    def open_withdrawals(self):
        self._goto("admin_withdrawals", title="Withdrawals")

    def open_agents(self):
        self._goto("admin_agents", title="Agents")

    def open_agent_approvals(self):
        self._goto("admin_agent_approvals", title="Agent Approvals")

    def open_users(self):
        self._goto("admin_users", title="Users")

    def open_transactions(self):
        self._goto("admin_transactions", title="Transactions")

    def open_revenue(self):
        self._goto("admin_revenue", title="Revenue")

    def open_fraud_alerts(self):
        self._goto("admin_fraud_alerts", title="Fraud Alerts")

    def open_escrow_disputes(self):
        self._goto("admin_escrow_disputes", title="Escrow Disputes")


Builder.load_string(KV)
