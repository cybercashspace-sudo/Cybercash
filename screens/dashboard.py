import json
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
import math
import os
import threading
import time
import webbrowser
from datetime import datetime, timezone

from kivy.clock import Clock
from kivy.core.window import Window
from kivy.lang import Builder
from kivy.metrics import dp, sp
from kivy.properties import BooleanProperty, NumericProperty, StringProperty
from kivy.uix.gridlayout import GridLayout
from kivymd.app import MDApp
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.button import MDIconButton
from kivymd.uix.card import MDCard
from kivymd.uix.fitimage import FitImage
from kivymd.uix.label import MDIcon, MDLabel
from kivymd.uix.screen import MDScreen

from api.client import api_client
from core.bottom_nav import BottomNavBar
from core.event_bus import AppEvents
from core.message_sanitizer import extract_backend_message, sanitize_backend_message
from core.paystack_checkout import open_paystack_checkout, warmup_paystack_checkout
from core.pull_refresh import PullToRefreshMixin
from core.session import session
from storage import get_wallet_balance_cache, save_wallet_balance_cache
from core.popup_manager import show_confirm_dialog, show_custom_dialog, show_message_dialog
from components.app_snackbar import show_app_snackbar
from utils.formatter import safe_float
from utils.transaction_details import transaction_detail_message

AGENT_REGISTRATION_FEE_GHS = 100.0
AGENT_STARTUP_LOAN_GHS = 50.0
AGENT_VERIFY_POLL_INTERVAL_SECONDS = 3
AGENT_VERIFY_MAX_POLLS = 40
FONT_REGULAR = "Roboto"
FONT_SEMIBOLD = "Roboto"
FONT_BOLD = "Roboto"
TX_CARD_BG = [0.09, 0.10, 0.12, 0.88]
TX_ICON_BG = [0.18, 0.24, 0.20, 0.96]
POSITIVE_COLOR = [0.61, 0.88, 0.72, 1]
NEGATIVE_COLOR = [0.98, 0.48, 0.41, 1]

KV = """
#:set BG (0.02, 0.02, 0.03, 1)
#:set BG_SOFT (0.24, 0.18, 0.11, 0.18)
#:set SURFACE (0.09, 0.10, 0.12, 0.84)
#:set SURFACE_SOFT (0.12, 0.14, 0.14, 0.88)
#:set GREEN_CARD (0.17, 0.30, 0.24, 0.96)
#:set GREEN_BTN (0.17, 0.28, 0.23, 0.96)
#:set GOLD (0.95, 0.80, 0.47, 1)
#:set GOLD_SOFT (0.92, 0.74, 0.36, 0.98)
#:set TEXT_MAIN (0.94, 0.93, 0.89, 1)
#:set TEXT_SUB (0.72, 0.72, 0.74, 1)
#:set FONT_REG "Roboto"
#:set FONT_SEMI "Roboto"
#:set FONT_BOLD "Roboto"
#:import sp kivy.metrics.sp
<DashboardScreen>:
    MDBoxLayout:
        orientation: "vertical"

        canvas.before:
            Color:
                rgba: app.ui_background
            Rectangle:
                pos: self.pos
                size: self.size
            Color:
                rgba: 0.40, 0.31, 0.15, 0.10
            Ellipse:
                pos: self.x + self.width * 0.20, self.y + self.height * 0.77
                size: self.width * 0.56, self.width * 0.56
            Color:
                rgba: 0.25, 0.39, 0.31, 0.20
            Ellipse:
                pos: self.x + self.width * 0.30, self.y + self.height * 0.48
                size: self.width * 0.70, self.width * 0.70
            Color:
                rgba: 0.18, 0.13, 0.08, 0.10
            Ellipse:
                pos: self.x + self.width * 0.10, self.y - self.height * 0.02
                size: self.width * 0.54, self.width * 0.54
            Color:
                rgba: app.ui_overlay
            RoundedRectangle:
                pos: self.x - dp(20), self.y + dp(36)
                size: self.width + dp(40), self.height * 0.62
                radius: [dp(42), dp(42), dp(16), dp(16)]
            Color:
                rgba: 1, 1, 1, 0.035
            RoundedRectangle:
                pos: self.x + dp(10), self.y + dp(10)
                size: self.width - dp(20), self.height - dp(20)
                radius: [dp(38)]

        PullRefreshScrollView:
            root_layout: root
            refresh_callback: root.pull_to_refresh
            spinner_color: app.gold
            circle_color: app.ui_background
            do_scroll_x: False
            bar_width: 0

            MDBoxLayout:
                orientation: "vertical"
                size_hint_y: None
                height: self.minimum_height
                size_hint_x: None
                width: min((self.parent.width if self.parent else root.width), dp(430))
                pos_hint: {"center_x": 0.5}
                padding: [dp(16 * root.layout_scale), dp(14 * root.layout_scale), dp(16 * root.layout_scale), dp(16 * root.layout_scale)]
                spacing: dp(11 * root.layout_scale)

                MDBoxLayout:
                    size_hint_y: None
                    height: dp(62 * root.layout_scale)

                    MDCard:
                        size_hint: None, None
                        size: dp(52 * root.layout_scale), dp(52 * root.layout_scale)
                        radius: [dp(26 * root.layout_scale)]
                        md_bg_color: 0.11, 0.12, 0.14, 0.90
                        line_color: [0.36, 0.31, 0.24, 0.34]
                        elevation: 0
                        padding: 0
                        ripple_behavior: True
                        pos_hint: {"center_y": 0.5}
                        on_release: root.go_to_settings()

                        MDAnchorLayout:
                            anchor_x: "center"
                            anchor_y: "center"

                            FitImage:
                                source: root.avatar_source
                                size_hint: None, None
                                size: dp(46 * root.layout_scale), dp(46 * root.layout_scale)
                                radius: [dp(23 * root.layout_scale)]

                    MDLabel:
                        text: "CYBER CASH"
                        halign: "center"
                        bold: True
                        font_style: "Title"
                        font_name: FONT_BOLD
                        font_size: sp(24 * root.text_scale)
                        theme_text_color: "Custom"
                        text_color: app.gold

                    FloatLayout:
                        size_hint: None, None
                        size: dp(52 * root.layout_scale), dp(54 * root.layout_scale)

                        MDCard:
                            size_hint: None, None
                            size: dp(44 * root.layout_scale), dp(44 * root.layout_scale)
                            radius: [dp(14 * root.layout_scale)]
                            md_bg_color: 0.11, 0.12, 0.14, 0.74
                            line_color: [0.36, 0.31, 0.24, 0.28]
                            elevation: 0
                            padding: 0
                            ripple_behavior: True
                            pos_hint: {"center_x": 0.5, "center_y": 0.5}
                            on_release: root.show_notifications()

                            MDIconButton:
                                icon: "bell-ring-outline"
                                size_hint: None, None
                                size: dp(32 * root.layout_scale), dp(32 * root.layout_scale)
                                icon_size: sp(23 * root.icon_scale)
                                pos: self.parent.center_x - self.width / 2, self.parent.center_y - self.height / 2
                                theme_text_color: "Custom"
                                text_color: app.gold
                                disabled: True

                        MDCard:
                            size_hint: None, None
                            size: dp(18 * root.layout_scale), dp(18 * root.layout_scale)
                            radius: [dp(9 * root.layout_scale)]
                            md_bg_color: 0.86, 0.18, 0.14, 1
                            pos_hint: {"center_x": 0.82, "center_y": 0.78}
                            elevation: 0
                            opacity: 1 if root.notification_badge_visible else 0
                            disabled: True

                            MDLabel:
                                text: root.notification_badge_text
                                halign: "center"
                                valign: "center"
                                theme_text_color: "Custom"
                                text_color: 1, 1, 1, 1
                                font_size: sp(10 * root.text_scale)
                                bold: True

                MDBoxLayout:
                    size_hint_y: None
                    height: "1dp"
                    canvas.before:
                        Color:
                            rgba: 0.48, 0.49, 0.52, 0.24
                        Rectangle:
                            pos: self.pos
                            size: self.size
                        Color:
                            rgba: 0.90, 0.75, 0.42, 0.24
                        Rectangle:
                            pos: self.center_x - self.width * 0.26, self.y - dp(1)
                            size: self.width * 0.52, dp(3)
                        Color:
                            rgba: 0.95, 0.81, 0.49, 0.90
                        Rectangle:
                            pos: self.center_x - self.width * 0.18, self.y
                            size: self.width * 0.36, self.height

                MDCard:
                    size_hint_y: None
                    height: dp(52 * root.layout_scale)
                    radius: [dp(14 * root.layout_scale)]
                    md_bg_color: app.ui_surface
                    line_color: [0.33, 0.31, 0.27, 0.42]
                    elevation: 0
                    padding: [dp(10 * root.layout_scale), dp(6 * root.layout_scale), dp(12 * root.layout_scale), dp(6 * root.layout_scale)]

                    MDBoxLayout:
                        spacing: dp(8 * root.layout_scale)

                        MDCard:
                            size_hint: None, None
                            size: dp(34 * root.layout_scale), dp(34 * root.layout_scale)
                            radius: [dp(11 * root.layout_scale)]
                            md_bg_color: 0.62, 0.48, 0.22, 0.48
                            elevation: 0
                            padding: 0

                            MDAnchorLayout:
                                anchor_x: "center"
                                anchor_y: "center"

                                MDIcon:
                                    icon: "card-account-details-outline"
                                    size_hint: None, None
                                    size: dp(24 * root.layout_scale), dp(24 * root.layout_scale)
                                    font_size: sp(18 * root.icon_scale)
                                    text_size: self.size
                                    halign: "center"
                                    valign: "center"
                                    theme_text_color: "Custom"
                                    text_color: 0.94, 0.78, 0.44, 1

                        MDLabel:
                            text: root.greeting_text
                            font_style: "Body"
                            font_name: FONT_SEMI
                            font_size: sp(16 * root.text_scale)
                            theme_text_color: "Custom"
                            text_color: app.ui_text_primary
                            shorten: True
                            shorten_from: "right"

                MDCard:
                    radius: [dp(22 * root.layout_scale)]
                    md_bg_color: app.ui_glass
                    line_color: [0.44, 0.63, 0.54, 0.50]
                    elevation: 0
                    padding: [dp(16 * root.layout_scale), dp(16 * root.layout_scale), dp(16 * root.layout_scale), dp(16 * root.layout_scale)]
                    size_hint_y: None
                    height: dp(178 * root.layout_scale)

                    canvas.before:
                        Color:
                            rgba: 0.27, 0.46, 0.37, 0.34
                        RoundedRectangle:
                            pos: self.x + dp(1), self.y + dp(1)
                            size: self.width - dp(2), self.height - dp(2)
                            radius: [dp(20)]
                        Color:
                            rgba: 0.82, 0.98, 0.75, 0.08
                        RoundedRectangle:
                            pos: self.x + dp(14), self.top - self.height * 0.34
                            size: self.width * 0.72, self.height * 0.24
                            radius: [dp(22)]
                        Color:
                            rgba: 0.05, 0.10, 0.10, 0.28
                        RoundedRectangle:
                            pos: self.center_x - dp(8), self.y + dp(10)
                            size: self.width * 0.62, self.height * 0.52
                            radius: [dp(34), dp(14), dp(24), dp(12)]

                    MDBoxLayout:
                        orientation: "vertical"
                        spacing: dp(8 * root.layout_scale)

                        MDBoxLayout:
                            size_hint_y: None
                            height: dp(42 * root.layout_scale)
                            spacing: dp(10 * root.layout_scale)

                            MDCard:
                                size_hint: None, None
                                size: dp(34 * root.layout_scale), dp(34 * root.layout_scale)
                                radius: [dp(11 * root.layout_scale)]
                                md_bg_color: 0.44, 0.66, 0.34, 0.92
                                pos_hint: {"center_y": 0.5}
                                padding: dp(6 * root.layout_scale)
                                elevation: 0

                                MDIcon:
                                    icon: "wallet-outline"
                                    font_size: sp(18 * root.icon_scale)
                                    size_hint: None, None
                                    size: dp(22 * root.layout_scale), dp(22 * root.layout_scale)
                                    pos_hint: {"center_x": 0.5, "center_y": 0.5}
                                    theme_text_color: "Custom"
                                    text_color: 0.91, 0.98, 0.83, 1
                                    halign: "center"
                                    valign: "center"
                                    text_size: self.size

                            MDLabel:
                                text: "Wallet Balance"
                                bold: True
                                font_style: "Body"
                                font_name: FONT_SEMI
                                font_size: sp(15 * root.text_scale)
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary
                                valign: "center"

                            MDCard:
                                size_hint: None, None
                                size: dp(38 * root.layout_scale), dp(38 * root.layout_scale)
                                radius: [dp(19 * root.layout_scale)]
                                md_bg_color: 0.12, 0.22, 0.19, 0.62
                                line_color: [0.55, 0.73, 0.62, 0.22]
                                pos_hint: {"center_y": 0.5}
                                padding: 0
                                elevation: 0
                                ripple_behavior: True
                                on_release: root.toggle_balance()

                                MDAnchorLayout:
                                    anchor_x: "center"
                                    anchor_y: "center"

                                    MDIcon:
                                        icon: "eye-off-outline" if root.balance_hidden else "eye-outline"
                                        size_hint: None, None
                                        size: dp(22 * root.layout_scale), dp(22 * root.layout_scale)
                                        font_size: sp(18 * root.icon_scale)
                                        text_size: self.size
                                        halign: "center"
                                        valign: "center"
                                        theme_text_color: "Custom"
                                        text_color: 0.90, 0.96, 0.84, 1
                        MDLabel:
                            text: root.balance_display
                            bold: True
                            font_style: "Headline"
                            font_name: FONT_BOLD
                            font_size: sp(37 * root.text_scale)
                            theme_text_color: "Custom"
                            text_color: app.gold
                        MDLabel:
                            text: root.balance_sync_label
                            size_hint_y: None
                            height: dp(16 * root.layout_scale)
                            font_size: sp(11 * root.text_scale)
                            theme_text_color: "Custom"
                            text_color: app.ui_text_secondary
                            shorten: True

                MDBoxLayout:
                    size_hint_y: None
                    height: dp(84 * root.layout_scale)
                    spacing: dp(10 * root.layout_scale)

                    MDCard:
                        radius: [dp(20 * root.layout_scale)]
                        md_bg_color: app.gold
                        line_color: [0.97, 0.86, 0.62, 0.76]
                        elevation: 0
                        ripple_behavior: True
                        padding: [dp(10 * root.layout_scale), dp(8 * root.layout_scale), dp(14 * root.layout_scale), dp(8 * root.layout_scale)]
                        on_release: root.go_to_deposit()
                        canvas.before:
                            Color:
                                rgba: 1, 0.95, 0.78, 0.15
                            RoundedRectangle:
                                pos: self.x + dp(2), self.top - self.height * 0.34
                                size: self.width - dp(4), self.height * 0.24
                                radius: [dp(18)]

                        MDBoxLayout:
                            spacing: dp(10 * root.layout_scale)

                            MDCard:
                                size_hint: None, None
                                size: dp(38 * root.layout_scale), dp(38 * root.layout_scale)
                                pos_hint: {"center_y": 0.5}
                                radius: [dp(11 * root.layout_scale)]
                                md_bg_color: 0.58, 0.40, 0.15, 0.56
                                elevation: 0
                                padding: 0

                                AnchorLayout:
                                    anchor_x: "center"
                                    anchor_y: "center"
                                    MDIconButton:
                                        icon: "plus"
                                        size_hint: None, None
                                        size: dp(30 * root.layout_scale), dp(30 * root.layout_scale)
                                        icon_size: sp(20 * root.icon_scale)
                                        theme_text_color: "Custom"
                                        text_color: 0.23, 0.17, 0.08, 1
                                        disabled: True

                            MDLabel:
                                text: "Deposit"
                                bold: True
                                valign: "center"
                                font_style: "Title"
                                font_name: FONT_BOLD
                                font_size: sp(16 * root.text_scale)
                                theme_text_color: "Custom"
                                text_color: 0, 0, 0, 1

                    MDCard:
                        radius: [dp(20 * root.layout_scale)]
                        md_bg_color: app.emerald
                        line_color: [0.59, 0.79, 0.66, 0.54]
                        elevation: 0
                        ripple_behavior: True
                        padding: [dp(10 * root.layout_scale), dp(8 * root.layout_scale), dp(14 * root.layout_scale), dp(8 * root.layout_scale)]
                        on_release: root.go_to_withdraw()
                        canvas.before:
                            Color:
                                rgba: 0.86, 0.96, 0.86, 0.08
                            RoundedRectangle:
                                pos: self.x + dp(2), self.top - self.height * 0.32
                                size: self.width - dp(4), self.height * 0.22
                                radius: [dp(18)]

                        MDBoxLayout:
                            spacing: dp(10 * root.layout_scale)

                            MDCard:
                                size_hint: None, None
                                size: dp(38 * root.layout_scale), dp(38 * root.layout_scale)
                                pos_hint: {"center_y": 0.5}
                                radius: [dp(11 * root.layout_scale)]
                                md_bg_color: 0.10, 0.24, 0.19, 0.82
                                elevation: 0
                                padding: 0

                                AnchorLayout:
                                    anchor_x: "center"
                                    anchor_y: "center"
                                    MDIconButton:
                                        icon: "cash-minus"
                                        size_hint: None, None
                                        size: dp(30 * root.layout_scale), dp(30 * root.layout_scale)
                                        icon_size: sp(20 * root.icon_scale)
                                        theme_text_color: "Custom"
                                        text_color: 0.78, 0.93, 0.77, 1
                                        disabled: True

                            MDBoxLayout:
                                orientation: "vertical"
                                spacing: dp(1 * root.layout_scale)

                                Widget:

                                MDLabel:
                                    text: "Withdraw"
                                    bold: True
                                    font_style: "Title"
                                    font_name: FONT_BOLD
                                    font_size: sp(16 * root.text_scale)
                                    theme_text_color: "Custom"
                                    text_color: app.ui_text_primary
                                    adaptive_height: True

                                MDLabel:
                                    text: "To active agent • total shown before confirm"
                                    theme_text_color: "Custom"
                                    text_color: 0.78, 0.93, 0.77, 1
                                    font_name: FONT_SEMI
                                    font_size: sp(11.5 * root.text_scale)
                                    adaptive_height: True

                                Widget:

                MDBoxLayout:
                    adaptive_height: True

                    MDLabel:
                        text: "Quick Actions"
                        font_style: "Title"
                        font_name: FONT_BOLD
                        font_size: sp(20 * root.text_scale)
                        theme_text_color: "Custom"
                        text_color: app.gold

                    MDTextButton:
                        text: "View All >"
                        theme_text_color: "Custom"
                        text_color: app.gold
                        font_size: sp(15 * root.text_scale)
                        on_release: root.go_to_transactions()

                MDGridLayout:
                    cols: root.quick_action_cols
                    adaptive_height: True
                    row_default_height: dp(112 * root.layout_scale)
                    row_force_default: True
                    spacing: dp(9 * root.layout_scale)

                    MDCard:
                        radius: [dp(16 * root.layout_scale)]
                        md_bg_color: app.ui_surface_soft
                        line_color: [0.31, 0.48, 0.41, 0.42]
                        elevation: 0
                        ripple_behavior: True
                        on_release: root.go_to_p2p_transfer()
                        padding: [dp(4 * root.layout_scale), dp(4 * root.layout_scale), dp(4 * root.layout_scale), dp(4 * root.layout_scale)]
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: "0dp"
                            MDIcon:
                                icon: "send"
                                font_size: sp(30 * root.icon_scale)
                                size_hint: None, None
                                size: dp(30 * root.layout_scale), dp(30 * root.layout_scale)
                                pos_hint: {"center_x": 0.5, "center_y": 0.5}
                                theme_text_color: "Custom"
                                text_color: 0.55, 0.84, 0.66, 1
                            MDLabel:
                                text: "Send"
                                halign: "center"
                                font_name: FONT_SEMI
                                font_size: sp(12 * root.text_scale)
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary

                    MDCard:
                        radius: [dp(16 * root.layout_scale)]
                        md_bg_color: app.ui_surface_soft
                        line_color: [0.35, 0.50, 0.41, 0.42]
                        elevation: 0
                        ripple_behavior: True
                        on_release: root.go_to_investments()
                        padding: [dp(4 * root.layout_scale), dp(4 * root.layout_scale), dp(4 * root.layout_scale), dp(4 * root.layout_scale)]
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: "0dp"
                            MDIcon:
                                icon: "finance"
                                font_size: sp(30 * root.icon_scale)
                                size_hint: None, None
                                size: dp(30 * root.layout_scale), dp(30 * root.layout_scale)
                                pos_hint: {"center_x": 0.5, "center_y": 0.5}
                                theme_text_color: "Custom"
                                text_color: 0.91, 0.75, 0.44, 1
                            MDLabel:
                                text: "Invest"
                                halign: "center"
                                font_name: FONT_SEMI
                                font_size: sp(12 * root.text_scale)
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary

                    MDCard:
                        radius: [dp(16 * root.layout_scale)]
                        md_bg_color: app.ui_surface_soft
                        line_color: [0.34, 0.48, 0.40, 0.38]
                        elevation: 0
                        ripple_behavior: True
                        on_release: root.go_to_loans()
                        padding: [dp(4 * root.layout_scale), dp(4 * root.layout_scale), dp(4 * root.layout_scale), dp(4 * root.layout_scale)]
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: "0dp"
                            MDIcon:
                                icon: "shield-check-outline"
                                font_size: sp(30 * root.icon_scale)
                                size_hint: None, None
                                size: dp(30 * root.layout_scale), dp(30 * root.layout_scale)
                                pos_hint: {"center_x": 0.5, "center_y": 0.5}
                                theme_text_color: "Custom"
                                text_color: 0.83, 0.92, 0.60, 1
                            MDLabel:
                                text: "Loan"
                                halign: "center"
                                font_name: FONT_SEMI
                                font_size: sp(12 * root.text_scale)
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary

                    MDCard:
                        radius: [dp(16 * root.layout_scale)]
                        md_bg_color: app.ui_surface_soft
                        line_color: [0.53, 0.41, 0.23, 0.40]
                        elevation: 0
                        ripple_behavior: True
                        on_release: root.open_more_actions()
                        padding: [dp(4 * root.layout_scale), dp(4 * root.layout_scale), dp(4 * root.layout_scale), dp(4 * root.layout_scale)]
                        MDBoxLayout:
                            orientation: "vertical"
                            spacing: "0dp"
                            MDIcon:
                                icon: "view-grid"
                                size_hint: None, None
                                size: dp(30 * root.layout_scale), dp(30 * root.layout_scale)
                                pos_hint: {"center_x": 0.5, "center_y": 0.5}
                                theme_text_color: "Custom"
                                text_color: 0.90, 0.75, 0.43, 1
                                font_size: sp(30 * root.icon_scale)
                            MDLabel:
                                text: "More"
                                halign: "center"
                                font_name: FONT_SEMI
                                font_size: sp(12 * root.text_scale)
                                theme_text_color: "Custom"
                                text_color: app.ui_text_primary

                MDBoxLayout:
                    adaptive_height: True

                    MDLabel:
                        text: "Recent Activity"
                        font_style: "Title"
                        font_name: FONT_BOLD
                        font_size: sp(20 * root.text_scale)
                        theme_text_color: "Custom"
                        text_color: app.ui_text_primary

                    MDTextButton:
                        text: "View All >"
                        theme_text_color: "Custom"
                        text_color: app.gold
                        font_size: sp(15 * root.text_scale)
                        on_release: root.go_to_transactions()

                MDBoxLayout:
                    id: recent_container
                    orientation: "vertical"
                    adaptive_height: True
                    spacing: dp(10 * root.layout_scale)

                MDBoxLayout:
                    adaptive_height: True
                    spacing: dp(8 * root.layout_scale)
                    size_hint_x: None
                    width: dp(88 * root.layout_scale)
                    pos_hint: {"center_x": 0.5}

                    Widget:
                        canvas.before:
                            Color:
                                rgba: 0.93, 0.77, 0.44, 1
                            RoundedRectangle:
                                pos: self.x + dp(2), self.center_y - dp(2)
                                size: self.width - dp(4), dp(4)
                                radius: [dp(2)]

                    Widget:
                        canvas.before:
                            Color:
                                rgba: 0.43, 0.44, 0.38, 0.58
                            RoundedRectangle:
                                pos: self.x + dp(2), self.center_y - dp(2)
                                size: self.width - dp(4), dp(4)
                                radius: [dp(2)]

                    Widget:
                        canvas.before:
                            Color:
                                rgba: 0.43, 0.44, 0.38, 0.58
                            RoundedRectangle:
                                pos: self.x + dp(2), self.center_y - dp(2)
                                size: self.width - dp(4), dp(4)
                                radius: [dp(2)]

                Widget:
                    size_hint_y: None
                    height: dp(8 * root.layout_scale)

        BottomNavBar:
            nav_variant: "default"
            active_target: "home"
            layout_scale: root.layout_scale
            text_scale: root.text_scale
            icon_scale: root.icon_scale
            bar_color: app.ui_surface
            active_color: app.gold
            inactive_color: app.ui_text_secondary
"""


class DashboardScreen(PullToRefreshMixin, MDScreen):
    layout_scale = NumericProperty(1.0)
    text_scale = NumericProperty(1.0)
    icon_scale = NumericProperty(1.0)
    quick_action_cols = NumericProperty(4)
    greeting_text = StringProperty("Welcome back")
    dashboard_status = StringProperty("Syncing your wallet...")
    avatar_source = StringProperty("")
    agent_quick_label = StringProperty("Become Agent")
    wallet_balance = NumericProperty(0.0)
    balance_loaded = BooleanProperty(False)
    balance_hidden = BooleanProperty(False)
    balance_display = StringProperty("GHS —")
    balance_sync_label = StringProperty("Loading live balance…")
    is_agent_valid = BooleanProperty(False)
    is_admin_user = BooleanProperty(False)
    notification_badge_text = StringProperty("")
    notification_badge_visible = BooleanProperty(False)

    def __init__(self, **kwargs):
        self._refresh_event = None
        self._is_loading = False
        self._load_sequence = 0
        self._session_fingerprint = ""
        self._welcome_popup_fingerprint = ""
        self._recent_activity_rows = []
        self._last_warning_popup = ""
        self._more_actions_dialog = None
        self._agent_verify_sequence = 0
        self._last_agent_reference = ""
        self._event_bus = None
        self._notification_event_bus = None
        self._realtime_refresh_trigger = Clock.create_trigger(self._on_realtime_refresh, 0.35)
        super().__init__(**kwargs)
        self.avatar_source = self._resolve_avatar_source()
        Window.bind(size=self._on_window_resize)
        self._refresh_responsive_metrics()

    @staticmethod
    def _resolve_avatar_source() -> str:
        return DashboardScreen._resolve_asset_source(
            "assets/cybercash_logo.png",
            "assets/cybercash_icon.png",
            "assets/avatar.png",
            "kivy_frontend/assets/avatar.png",
            "kivy_frontend/assets/avatars/0249945389.png",
        )

    @staticmethod
    def _resolve_asset_source(*candidates: str) -> str:
        for candidate in candidates:
            if os.path.exists(candidate):
                return candidate
        return ""

    def _wallet_cache_account_key(self) -> str:
        """Create a non-reversible cache namespace from the signed-in account identifier."""
        app = MDApp.get_running_app()
        app_state = getattr(app, "app_state", None) if app is not None else None
        users = [
            getattr(app_state, "user", {}) if app_state is not None else {},
            session.get_user() or {},
        ]
        for user in users:
            if not isinstance(user, dict):
                continue
            for field in ("momo_number", "phone_number", "phone", "mobile", "identifier", "user_id", "id", "email"):
                value = str(user.get(field) or "").strip()
                if not value:
                    continue
                digits = "".join(ch for ch in value if ch.isdigit())
                if field in {"momo_number", "phone_number", "phone", "mobile"} or (
                    field == "identifier" and len(digits) >= 8
                ):
                    if len(digits) < 8:
                        continue
                    return hashlib.sha256(f"phone:{digits}".encode("utf-8")).hexdigest()
                normalized = value.lower()
                if len(normalized) < 6:
                    continue
                return hashlib.sha256(f"{field}:{normalized}".encode("utf-8")).hexdigest()
        pending_momo = str(getattr(app, "pending_momo", "") or "").strip() if app is not None else ""
        digits = "".join(ch for ch in pending_momo if ch.isdigit())
        if len(digits) >= 8:
            return hashlib.sha256(f"momo_number:{digits}".encode("utf-8")).hexdigest()
        return ""

    def _restore_cached_wallet_balance(self) -> None:
        account_key = self._wallet_cache_account_key()
        cached = get_wallet_balance_cache(account_key) if account_key else None
        if not isinstance(cached, dict):
            self.balance_sync_label = "Loading live balance…"
            return
        try:
            balance = float(cached.get("balance"))
            if not math.isfinite(balance) or balance < 0:
                return
        except (TypeError, ValueError, OverflowError):
            return
        self.wallet_balance = balance
        self.balance_loaded = True
        self._update_balance_display()
        self.balance_sync_label = "Saved balance · syncing live"

    def _save_wallet_balance_cache(self, balance: float) -> None:
        account_key = self._wallet_cache_account_key()
        if not account_key:
            return
        try:
            threading.Thread(
                target=save_wallet_balance_cache,
                args=(account_key, balance),
                daemon=True,
                name="wallet-balance-cache",
            ).start()
        except Exception:
            pass

    def on_pre_enter(self):
        app = MDApp.get_running_app()
        token = str(getattr(app, "access_token", "") or "").strip()
        fingerprint = hashlib.sha256(token.encode("utf-8")).hexdigest() if token else ""
        if fingerprint != self._session_fingerprint:
            # Never carry one account's private wallet data into another session.
            self.wallet_balance = 0.0
            self.balance_loaded = False
            self._recent_activity_rows = []
            self._render_recent_activity([])
            self._session_fingerprint = fingerprint
            if token:
                self._restore_cached_wallet_balance()
            else:
                self.balance_sync_label = "Sign in to load your balance"
        self._refresh_responsive_metrics()
        self.is_admin_user = self._has_admin_access()
        self._refresh_notification_badge()
        self.load_dashboard_data()

    def on_enter(self):
        app = MDApp.get_running_app()
        self._event_bus = getattr(app, "event_bus", None)
        if self._event_bus is not None:
            self._event_bus.subscribe(AppEvents.WALLET_UPDATED, self._schedule_realtime_refresh)
            self._event_bus.subscribe(AppEvents.TRANSACTION_CREATED, self._schedule_realtime_refresh)
        self._notification_event_bus = getattr(app, "event_bus", None)
        if self._notification_event_bus is not None:
            for event_name in (AppEvents.NOTIFICATIONS_UPDATED, AppEvents.NOTIFICATION_RECEIVED, "NotificationCreated"):
                self._notification_event_bus.subscribe(event_name, self._schedule_notification_badge_refresh)
        if not self._refresh_event:
            # Wallet/transaction events refresh immediately; this is only a fallback poll.
            self._refresh_event = Clock.schedule_interval(lambda _dt: self.load_dashboard_data(), 120)

    def on_leave(self):
        if self._event_bus is not None:
            self._event_bus.unsubscribe(AppEvents.WALLET_UPDATED, self._schedule_realtime_refresh)
            self._event_bus.unsubscribe(AppEvents.TRANSACTION_CREATED, self._schedule_realtime_refresh)
            self._event_bus = None
        if self._notification_event_bus is not None:
            for event_name in (AppEvents.NOTIFICATIONS_UPDATED, AppEvents.NOTIFICATION_RECEIVED, "NotificationCreated"):
                self._notification_event_bus.unsubscribe(event_name, self._schedule_notification_badge_refresh)
            self._notification_event_bus = None
        if self._refresh_event:
            self._refresh_event.cancel()
            self._refresh_event = None
        if self._realtime_refresh_trigger is not None:
            self._realtime_refresh_trigger.cancel()
        self._agent_verify_sequence += 1
        self._load_sequence += 1
        self._close_more_actions_dialog()

    def _schedule_realtime_refresh(self, _payload=None):
        if isinstance(_payload, dict):
            app = MDApp.get_running_app()
            token = str(getattr(app, "access_token", "") or "").strip() if app else ""
            fingerprint = hashlib.sha256(token.encode("utf-8")).hexdigest() if token else ""
            payload_fingerprint = str(_payload.get("session_fingerprint") or "").strip()
            if payload_fingerprint and payload_fingerprint != fingerprint:
                return
            if _payload.get("confirmed") and "balance" in _payload:
                try:
                    value = float(_payload.get("balance"))
                    if math.isfinite(value):
                        self.wallet_balance = value
                        self.balance_loaded = True
                        self._update_balance_display()
                        self.dashboard_status = "Balance updated just now"
                except (TypeError, ValueError, OverflowError):
                    pass

        trigger = getattr(self, "_realtime_refresh_trigger", None)
        if trigger is not None:
            trigger()

    def _on_realtime_refresh(self, _dt):
        if self.manager and self.manager.current == self.name:
            self.load_dashboard_data()

    def _schedule_notification_badge_refresh(self, _payload=None):
        Clock.schedule_once(lambda _dt: self._refresh_notification_badge(), 0)

    def _refresh_notification_badge(self, *_args):
        app = MDApp.get_running_app()
        manager = getattr(app, "notification_manager", None) if app is not None else None
        unread = getattr(manager, "unread", None)
        if unread is None:
            app_state = getattr(app, "app_state", None) if app is not None else None
            unread = getattr(app_state, "unread_notifications", 0)
        try:
            unread_count = max(0, int(unread or 0))
        except (TypeError, ValueError):
            unread_count = 0
        self.notification_badge_visible = unread_count > 0
        self.notification_badge_text = str(unread_count) if unread_count < 100 else "99+"

    def on_parent(self, _instance, parent):
        if parent is None:
            Window.unbind(size=self._on_window_resize)
            self.on_leave()

    def toggle_balance(self):
        self.balance_hidden = not self.balance_hidden
        self._update_balance_display()

    @staticmethod
    def _clamp(value: float, minimum: float, maximum: float) -> float:
        return max(minimum, min(maximum, float(value)))

    def _on_window_resize(self, *_args):
        self._refresh_responsive_metrics()

    def _refresh_responsive_metrics(self):
        width, height = Window.size
        base_width = 390.0
        base_height = 844.0
        width_ratio = float(width or base_width) / base_width
        height_ratio = float(height or base_height) / base_height
        compact_penalty = 0.94 if width < 360 else 1.0
        layout = self._clamp((width_ratio * 0.68 + height_ratio * 0.32) * compact_penalty, 0.78, 1.12)
        text = self._clamp(layout * (0.98 if width < 360 else 1.0), 0.86, 1.08)
        icon = self._clamp(layout * 1.02, 0.88, 1.10)

        self.layout_scale = layout
        self.text_scale = text
        self.icon_scale = icon
        self.quick_action_cols = 4 if width >= 360 else 2

    def _update_balance_display(self):
        if self.balance_hidden:
            self.balance_display = "GHS ****.**" if self.balance_loaded else "GHS ****"
        elif not self.balance_loaded:
            self.balance_display = "GHS —"
        else:
            self.balance_display = f"GHS {float(self.wallet_balance or 0.0):,.2f}"

    @staticmethod
    def _format_amount(amount: float) -> str:
        value = safe_float(amount)
        if abs(value - int(value)) < 1e-9:
            return f"{int(value):,}"
        return f"{value:,.2f}"

    @staticmethod
    def _format_currency(value: object) -> str:
        return f"{safe_float(value):,.2f}"

    @staticmethod
    def _safe_first_name(value: str) -> str:
        raw = str(value or "").strip()
        if not raw:
            return ""
        first = raw.split()[0].strip()
        if not first or first.isdigit():
            return ""
        return first[:24]

    def _set_greeting(self, name: str = "") -> None:
        first_name = self._safe_first_name(name)
        self.greeting_text = f"Hello, {first_name}" if first_name else "Welcome back"

    @staticmethod
    def _friendly_sync_message(raw_message: str, fallback: str) -> str:
        text = str(raw_message or "").strip()
        if not text:
            return fallback

        lower = text.lower()
        if (
            "unable to connect to the remote server" in lower
            or "connection refused" in lower
            or "wallet sync unavailable" in lower
        ):
            return "Connection issue. Check internet and try again."
        if "timed out" in lower or "timeout" in lower:
            return "Request took too long. Please try again."
        if "unauthorized" in lower or "forbidden" in lower:
            return "Session expired. Please sign in again."
        if "too many attempts" in lower:
            return "Too many requests. Please wait a moment and try again."
        if "unable to load wallet balance" in lower:
            return "Unable to load wallet balance right now."
        if "unable to load activity" in lower or "activity sync unavailable" in lower:
            return "Unable to load activity right now."
        return text

    def _extract_detail(self, payload: object) -> str:
        return extract_backend_message(payload)

    def _show_warning_popup(self, message: str):
        msg = str(message or "").strip()
        if not msg or msg == self._last_warning_popup:
            return
        self._last_warning_popup = msg
        show_message_dialog(
            self,
            title="Sync Notice",
            message=msg,
            close_label="Close",
        )

    @staticmethod
    def _parse_metadata(tx: dict) -> dict:
        raw_metadata = tx.get("metadata_json")
        if isinstance(raw_metadata, dict):
            return raw_metadata
        if isinstance(raw_metadata, str) and raw_metadata.strip():
            try:
                parsed = json.loads(raw_metadata)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                return {}
        return {}

    def _friendly_title(self, tx: dict) -> str:
        tx_type = str(tx.get("type", "") or "").strip().lower()
        metadata = self._parse_metadata(tx)

        if tx_type == "transfer":
            transfer_kind = str(metadata.get("transfer_kind", "") or "").strip().lower()
            direction = str(metadata.get("direction", "")).lower()
            if transfer_kind == "withdraw_to_agent":
                return "Agent Withdrawal Received" if direction == "receive" else "Withdraw To Agent"
            if transfer_kind == "wallet_transfer":
                return "P2P Received" if direction == "receive" else "P2P Transfer"
            return "Transfer Received" if direction == "receive" else "Funds Transfer"

        mapping = {
            "agent_deposit": "Deposit from Agent",
            "agent_withdrawal": "Agent Withdrawal",
            "funding": "Paystack Deposit",
            "airtime": "Airtime Purchase",
            "data": "Data Bundle Purchase",
            "loan_disburse": "Loan Disbursement",
            "investment_create": "Investment Deposit",
            "investment_payout": "Investment Payout",
        }
        if tx_type in mapping:
            return mapping[tx_type]
        return tx_type.replace("_", " ").title() if tx_type else "Transaction"

    def _transfer_breakdown_text(self, tx: dict) -> str:
        tx_type = str(tx.get("type", "") or "").strip().lower()
        if tx_type != "transfer":
            return ""

        metadata = self._parse_metadata(tx)
        transfer_kind = str(metadata.get("transfer_kind", "") or "").strip().lower()
        direction = str(metadata.get("direction", "") or "").strip().lower()
        if transfer_kind not in {"withdraw_to_agent", "wallet_transfer"} or direction != "send":
            return ""

        transferred_amount = metadata.get("transferred_amount", 0.0)
        transfer_fee = metadata.get("transfer_fee", 0.0)
        transfer_fee_rate = safe_float(metadata.get("transfer_fee_rate", 0.0))
        total_debited = metadata.get("total_debited", tx.get("amount", 0.0))
        if transfer_kind == "withdraw_to_agent":
            return (
                f"Agent receives GHS {self._format_currency(transferred_amount)} | "
                f"Total wallet debit GHS {self._format_currency(total_debited)}"
            )
        fee_label = f"Fee ({transfer_fee_rate * 100:.1f}%)" if transfer_fee_rate > 0 else "Fee"
        if transfer_kind == "wallet_transfer" and transfer_fee_rate > 0:
            try:
                feeable_amount = float(metadata.get("p2p_feeable_amount", 0.0) or 0.0)
            except Exception:
                feeable_amount = 0.0
            if feeable_amount > 0:
                fee_label = f"Fee ({transfer_fee_rate * 100:.1f}% on GHS {self._format_currency(feeable_amount)})"
            elif safe_float(transfer_fee) <= 0:
                fee_label = "Fee (free today)"
        return (
            f"Amt GHS {self._format_currency(transferred_amount)} | "
            f"{fee_label} GHS {self._format_currency(transfer_fee)} | "
            f"Total GHS {self._format_currency(total_debited)}"
        )

    def _friendly_time(self, timestamp: str) -> str:
        raw = str(timestamp or "").strip()
        if not raw:
            return "Today"
        try:
            dt_value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            now = datetime.now(timezone.utc)
            tx_day = dt_value.astimezone(timezone.utc).date()
            if tx_day == now.date():
                return "Today"
            if (now.date() - tx_day).days == 1:
                return "Yesterday"
            return dt_value.strftime("%d %b")
        except Exception:
            return "Recent"

    def _friendly_icon(self, tx: dict) -> tuple[str, list[float]]:
        amount = safe_float(tx.get("amount", 0.0))
        positive = amount >= 0
        icon = "arrow-top-right" if positive else "arrow-bottom-right"
        color = POSITIVE_COLOR if positive else NEGATIVE_COLOR
        return icon, color

    def _show_recent_transaction_details(self, tx: dict) -> None:
        show_message_dialog(
            self,
            title="Transaction details",
            message=transaction_detail_message(tx, self._friendly_title(tx)),
            close_label="Close",
        )

    def _build_recent_item(self, tx: dict) -> MDCard:
        app = MDApp.get_running_app()
        amount = safe_float(tx.get("amount", 0.0))
        positive = amount >= 0
        sign = "+" if positive else "-"
        icon_name, icon_color = self._friendly_icon(tx)
        layout_scale = float(self.layout_scale or 1.0)
        text_scale = float(self.text_scale or 1.0)
        icon_scale = float(self.icon_scale or 1.0)
        icon_base = list(app.emerald[:3] if positive else app.error[:3])
        icon_bg = icon_base + [0.24 if positive else 0.22]
        icon_line = icon_base + [0.34 if positive else 0.28]

        card = MDCard(
            size_hint_y=None,
            height=dp(74 * layout_scale),
            radius=[dp(16 * layout_scale)],
            md_bg_color=app.ui_surface,
            padding=[dp(10 * layout_scale), dp(8 * layout_scale), dp(12 * layout_scale), dp(8 * layout_scale)],
            line_color=[0.20, 0.23, 0.28, 0.62],
            elevation=0,
        )
        card.bind(on_release=lambda *_args, record=dict(tx): self._show_recent_transaction_details(record))
        row = MDBoxLayout(
            orientation="horizontal",
            spacing=dp(9 * layout_scale),
            size_hint_y=None,
            height=dp(50 * layout_scale),
        )

        icon_wrap = MDCard(
            size_hint=(None, None),
            size=(dp(42 * layout_scale), dp(42 * layout_scale)),
            radius=[dp(12 * layout_scale)],
            md_bg_color=icon_bg,
            line_color=icon_line,
            elevation=0,
        )
        icon_button = MDIconButton(
            icon=icon_name,
            pos_hint={"center_x": 0.5, "center_y": 0.5},
            size_hint=(None, None),
            size=(dp(22 * layout_scale), dp(22 * layout_scale)),
            theme_text_color="Custom",
            text_color=icon_color,
            icon_size=f"{20 * icon_scale:.1f}sp",
            disabled=True,
        )
        icon_wrap.add_widget(icon_button)

        text_col = MDBoxLayout(
            orientation="vertical",
            spacing=dp(3 * layout_scale),
            size_hint_x=1,
            size_hint_y=None,
            height=dp(42 * layout_scale),
        )
        title_label = MDLabel(
            text=self._friendly_title(tx),
            font_style="Title",
            font_name=FONT_SEMIBOLD,
            font_size=sp(14 * text_scale),
            bold=True,
            theme_text_color="Custom",
            text_color=app.ui_text_primary,
            shorten=True,
            shorten_from="right",
            size_hint_y=None,
            height=dp(21 * layout_scale),
            max_lines=1,
        )
        title_label.bind(width=lambda label, width: setattr(label, "text_size", (width, None)))
        text_col.add_widget(title_label)
        time_label = MDLabel(
            text=self._friendly_time(str(tx.get("timestamp") or tx.get("created_at") or "")),
            font_style="Body",
            font_name=FONT_REGULAR,
            font_size=sp(10.5 * text_scale),
            theme_text_color="Custom",
            text_color=app.ui_text_secondary,
            size_hint_y=None,
            height=dp(17 * layout_scale),
            max_lines=1,
        )
        time_label.bind(width=lambda label, width: setattr(label, "text_size", (width, None)))
        text_col.add_widget(time_label)

        amount_label = MDLabel(
            text=f"{sign} GHS {self._format_amount(abs(amount))}",
            size_hint_x=None,
            width=dp(124 * layout_scale),
            size_hint_y=None,
            height=dp(42 * layout_scale),
            halign="right",
            valign="center",
            font_name=FONT_SEMIBOLD,
            font_size=sp(12.5 * text_scale),
            bold=True,
            theme_text_color="Custom",
            text_color=app.emerald if positive else app.error,
            shorten=True,
            shorten_from="left",
            max_lines=1,
        )
        amount_label.bind(width=lambda label, width: setattr(label, "text_size", (width, None)))

        row.add_widget(icon_wrap)
        row.add_widget(text_col)
        row.add_widget(amount_label)
        card.add_widget(row)
        return card

    def _render_recent_activity(self, rows: list[dict]):
        container = self.ids.recent_container
        container.clear_widgets()

        if not rows:
            app = MDApp.get_running_app()
            container.add_widget(
                MDLabel(
                    text="No recent activity yet" if self.balance_loaded else "Activity will appear after your wallet syncs",
                    adaptive_height=True,
                    theme_text_color="Custom",
                    text_color=getattr(app, "ui_text_secondary", [0.7, 0.7, 0.7, 1]),
                    font_size=sp(13 * float(self.text_scale or 1.0)),
                )
            )
            return

        for tx in rows[:2]:
            container.add_widget(self._build_recent_item(tx))

    def _load_dashboard_worker(self, token: str, sequence: int):
        headers = {"Authorization": f"Bearer {token}"}
        wallet_data = {}
        wallet_loaded = False
        tx_rows = []
        tx_loaded = False
        greeting_name = ""
        error_text = ""
        is_agent_valid = False
        agent_status = ""
        profile_payload = None
        app = MDApp.get_running_app()
        user = getattr(getattr(app, "app_state", None), "user", {}) or {}
        full_name = str(
            user.get("first_name") or user.get("full_name") or user.get("name")
            or getattr(app, "user_name", "") or ""
        ).strip()
        greeting_name = full_name.split()[0] if full_name else ""
        user_role = str(getattr(app, "user_role", "") or "").strip().lower()
        user_is_agent = bool(getattr(app, "is_agent_active", False) or user_role == "agent")

        # Start independent reads together, but apply wallet and activity as soon
        # as either arrives. Never make visible live balance wait behind a slow
        # profile or agent lookup. Regular users do not need the agent-only route.
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="dashboard-read") as executor:
            futures = {
                executor.submit(api_client.get, "/auth/me", headers=headers, timeout=(4, 8)): "profile",
                executor.submit(api_client.get, "/wallet/me", headers=headers, timeout=(4, 8)): "wallet",
                executor.submit(
                    api_client.get,
                    "/wallet/transactions/me",
                    params={"limit": 8},
                    headers=headers,
                    timeout=(4, 8),
                ): "transactions",
            }
            if user_is_agent:
                futures[executor.submit(api_client.get, "/agents/me", headers=headers, timeout=(4, 8))] = "agent"

            results = {}
            for future in as_completed(futures):
                kind = futures[future]
                try:
                    result = future.result()
                except Exception:
                    result = {"ok": False, "data": [] if kind == "transactions" else {}}
                results[kind] = result
                if kind in {"wallet", "transactions"}:
                    Clock.schedule_once(
                        lambda _dt, result=result, kind=kind: self._apply_dashboard_progress(
                            kind=kind, result=result, token=token, sequence=sequence
                        ),
                        0,
                    )

        profile_result = results.get("profile", {"ok": False, "data": {}})
        agent_result = results.get("agent", {"ok": False, "data": {}})
        wallet_result = results.get("wallet", {"ok": False, "data": {}})
        tx_result = results.get("transactions", {"ok": False, "data": []})

        # Login-time profile lookup can fail transiently. Recheck the authoritative
        # role on dashboard load so legitimate admins are not hidden by stale state.
        candidate = profile_result.get("data", {})
        if profile_result.get("ok") and isinstance(candidate, dict):
            profile_payload = candidate

        agent_payload = agent_result.get("data", {})
        if agent_result.get("ok") and isinstance(agent_payload, dict):
            agent_status = str(agent_payload.get("status", "") or "").strip().lower()
            is_agent_valid = agent_status == "active"
        elif isinstance(agent_payload, dict):
            detail = str(agent_payload.get("detail", "") or "").lower()
            if "not found" in detail or "not registered" in detail:
                agent_status = "not_registered"
            elif "not active" in detail:
                agent_status = "pending"
            elif "forbidden" in detail:
                agent_status = "pending"

        if user_is_agent and is_agent_valid:
            agent_status = "active"

        wallet_payload = wallet_result.get("data", {})
        if wallet_result.get("ok") and isinstance(wallet_payload, dict) and "balance" in wallet_payload:
            wallet_data = wallet_payload
            wallet_loaded = True
        else:
            raw_detail = self._extract_detail(wallet_payload) or "Unable to load wallet balance."
            error_text = self._friendly_sync_message(raw_detail, "Unable to load wallet balance right now.")

        tx_payload = tx_result.get("data", [])
        if tx_result.get("ok") and isinstance(tx_payload, list):
            tx_rows = [row for row in tx_payload if isinstance(row, dict)]
            tx_loaded = True
        elif not error_text:
            raw_detail = self._extract_detail(tx_payload) or "Unable to load activity."
            error_text = self._friendly_sync_message(raw_detail, "Unable to load activity right now.")

        Clock.schedule_once(
            lambda _dt: self._apply_dashboard_data(
                wallet_data=wallet_data,
                wallet_loaded=wallet_loaded,
                tx_rows=tx_rows,
                tx_loaded=tx_loaded,
                error_text=error_text,
                greeting_name=greeting_name,
                is_agent_valid=is_agent_valid,
                agent_status=agent_status,
                profile_payload=profile_payload,
                token=token,
                sequence=sequence,
            )
        )

    def _apply_dashboard_progress(self, *, kind: str, result: dict, token: str, sequence: int):
        """Paint fast dashboard sections as soon as their live responses arrive."""
        if sequence != self._load_sequence or not self.parent:
            return
        app = MDApp.get_running_app()
        if app is None or str(getattr(app, "access_token", "") or "").strip() != token:
            return
        payload = result.get("data", {}) if isinstance(result, dict) else {}
        if not result.get("ok"):
            return

        if kind == "wallet" and isinstance(payload, dict) and "balance" in payload:
            try:
                balance = float(payload.get("balance", 0.0) or 0.0)
                if not math.isfinite(balance):
                    return
            except (TypeError, ValueError, OverflowError):
                return
            self.wallet_balance = balance
            self.balance_loaded = True
            self._update_balance_display()
            self.balance_sync_label = "Updated just now"
            self._save_wallet_balance_cache(balance)
            self.dashboard_status = "Balance updated just now"
        elif kind == "transactions" and isinstance(payload, list):
            self._recent_activity_rows = [row for row in payload if isinstance(row, dict)]
            self._render_recent_activity(self._recent_activity_rows)

    def _apply_dashboard_data(
        self,
        wallet_data: dict,
        wallet_loaded: bool,
        tx_rows: list[dict],
        error_text: str,
        tx_loaded: bool = False,
        greeting_name: str = "",
        is_agent_valid: bool = False,
        agent_status: str = "",
        profile_payload: dict | None = None,
        token: str = "",
        sequence: int = 0,
    ):
        if sequence != self._load_sequence:
            self._is_loading = False
            if self.manager and self.manager.current == self.name:
                Clock.schedule_once(lambda _dt: self.load_dashboard_data(), 0)
            else:
                self._finish_pull_refresh()
            return
        if not self.parent:
            self._finish_pull_refresh()
            return
        self._is_loading = False
        if isinstance(profile_payload, dict):
            app = MDApp.get_running_app()
            # Protect account switches from delayed profile responses.
            if app is not None and str(getattr(app, "access_token", "") or "").strip() == token:
                role = str(profile_payload.get("role") or "").strip().lower()
                is_admin = bool(profile_payload.get("is_admin") or role in {"admin", "super_admin"})
                is_agent = bool(profile_payload.get("is_agent") or role == "agent")
                previous_admin_access = bool(getattr(app, "is_admin", False))
                app.is_admin = is_admin
                app.user_role = role or ("admin" if is_admin else "agent" if is_agent else "user")
                app.is_agent_active = is_agent
                app_state = getattr(app, "app_state", None)
                if app_state is not None and hasattr(app_state, "set_user"):
                    try:
                        app_state.set_user(profile_payload)
                    except Exception:
                        pass
                try:
                    session.set_user(profile_payload)
                except Exception:
                    pass
                self.is_admin_user = self._has_admin_access()
                if previous_admin_access != is_admin:
                    self._close_more_actions_dialog()
        self.is_agent_valid = bool(is_agent_valid)
        self.agent_quick_label = "Agent Dashboard" if self.is_agent_valid else "Become Agent"
        if greeting_name:
            self._set_greeting(greeting_name)

        if wallet_loaded:
            try:
                balance = float(wallet_data.get("balance", 0.0) or 0.0)
                if not (balance == balance and abs(balance) != float("inf")):
                    raise ValueError("Invalid wallet balance")
            except (TypeError, ValueError, OverflowError):
                wallet_loaded = False
                error_text = "Unable to read your wallet balance. Please try again."
        if wallet_loaded:
            self.wallet_balance = balance
            self.balance_loaded = True
            self._update_balance_display()
            self.balance_sync_label = "Updated just now"
            self._save_wallet_balance_cache(balance)
            self.dashboard_status = "Updated just now"
        else:
            self._update_balance_display()
            self.balance_sync_label = (
                "Saved balance · refresh unavailable"
                if self.balance_loaded
                else "Balance unavailable"
            )
            self.dashboard_status = (
                "Couldn’t refresh. Showing your last synced balance."
                if self.balance_loaded
                else error_text or "Wallet balance is temporarily unavailable."
            )

        if tx_loaded:
            self._recent_activity_rows = list(tx_rows or [])
            self._render_recent_activity(self._recent_activity_rows)
        else:
            self._render_recent_activity(self._recent_activity_rows)
            if error_text and not self.balance_loaded:
                self.dashboard_status = error_text
        if not error_text:
            self._last_warning_popup = ""
            app = MDApp.get_running_app()
            active_token = str(getattr(app, "access_token", "") or "").strip() if app else ""
            fingerprint = hashlib.sha256(active_token.encode("utf-8")).hexdigest() if active_token else ""
            if wallet_loaded and tx_loaded and fingerprint and fingerprint != self._welcome_popup_fingerprint:
                self._welcome_popup_fingerprint = fingerprint
                welcome_name = self._safe_first_name(greeting_name) or "back"
                show_message_dialog(
                    self,
                    title="Welcome Back",
                    message=f"Welcome {welcome_name}. Your dashboard is up to date and your live wallet balance is GHS {balance:,.2f}.",
                    close_label="Continue",
                )
        else:
            self._show_warning_popup(self._friendly_sync_message(error_text, "Dashboard sync is temporarily unavailable."))
        self._finish_pull_refresh()

    def load_dashboard_data(self):
        if self._is_loading:
            return

        app = MDApp.get_running_app()
        token = str(getattr(app, "access_token", "") or "").strip()
        pending_momo = str(getattr(app, "pending_momo", "") or "").strip()
        if pending_momo:
            self._set_greeting("" if pending_momo.isdigit() else pending_momo)

        if not token:
            self.wallet_balance = 0.0
            self.balance_loaded = False
            self._recent_activity_rows = []
            self._update_balance_display()
            self.dashboard_status = "Sign in to view your wallet balance."
            self._render_recent_activity([])
            return

        self._is_loading = True
        self._load_sequence += 1
        sequence = self._load_sequence
        self.balance_sync_label = "Refreshing live balance…" if self.balance_loaded else "Loading live balance…"
        self.dashboard_status = "Loading dashboard..."
        try:
            threading.Thread(target=self._load_dashboard_worker, args=(token, sequence), daemon=True).start()
        except Exception:
            self._is_loading = False
            message = "Dashboard is temporarily unavailable. Please try again."
            self.dashboard_status = message
            self._show_warning_popup(message)
            self._finish_pull_refresh()

    def _go_to_screen(self, screen_name: str):
        app = MDApp.get_running_app()
        if app is not None and hasattr(app, "go_to_screen"):
            return app.go_to_screen(screen_name, fallback="home", transition_style="fade")
        if self.manager and self.manager.has_screen(screen_name):
            self.manager.current = screen_name
            return True
        return False

    @staticmethod
    def _has_admin_access() -> bool:
        app = MDApp.get_running_app()
        if app is None:
            return False
        checker = getattr(app, "_is_admin_account", None)
        if callable(checker):
            return bool(checker())
        role = str(getattr(app, "user_role", "") or "").strip().lower()
        return bool(getattr(app, "is_admin", False)) or role in {"admin", "super_admin"}

    def go_to_wallet(self):
        self._go_to_screen("wallet")

    def go_to_deposit(self):
        self._go_to_screen("deposit")

    def go_to_withdraw(self):
        self._go_to_screen("withdraw")

    def go_to_p2p_transfer(self):
        self._go_to_screen("p2p_transfer")

    def go_to_agent(self):
        if self.is_agent_valid and self.manager and self.manager.has_screen("agent"):
            self._go_to_screen("agent")
            return
        self._confirm_become_agent()

    def go_to_transactions(self):
        self._go_to_screen("transactions")

    def go_to_settings(self):
        self._go_to_screen("settings")

    def go_to_loans(self):
        self._go_to_screen("loans")

    def go_to_investments(self):
        self._go_to_screen("investments")

    def _auth_headers(self) -> dict:
        app = MDApp.get_running_app()
        token = str(getattr(app, "access_token", "") or "").strip()
        return {"Authorization": f"Bearer {token}"} if token else {}

    def _friendly_agent_error(self, detail: str) -> str:
        message = str(detail or "").strip()
        normalized = message.lower()
        if "already an active agent" in normalized:
            return "Agent profile is already active. Opening Agent Dashboard."
        if "already an agent" in normalized:
            return "You already have an agent profile. We'll check its status."
        if "pending agent registration" in normalized:
            return "You already have a pending agent registration. Complete the Paystack payment to continue."
        if "payment verification failed" in normalized and "pending" in normalized:
            return "Payment is still processing. Please wait while we confirm your registration."
        if "a valid email or phone number is required" in normalized:
            return "Add a valid registered number or email to continue with agent registration."
        if "unauthorized" in normalized or "could not validate credentials" in normalized:
            return "Please sign in again to continue agent registration."
        return message or "Unable to complete agent registration right now."

    def _confirm_become_agent(self):
        self._close_more_actions_dialog()
        show_confirm_dialog(
            self,
            title="Become Agent",
            message=(
                f"Register as an agent with a one-time Paystack fee of GHS {AGENT_REGISTRATION_FEE_GHS:,.2f}. "
                f"After successful payment, GHS {AGENT_STARTUP_LOAN_GHS:,.2f} startup float "
                "is credited instantly as non-withdrawable capital."
            ),
            on_confirm=self._initiate_agent_registration,
            confirm_label="Pay GHS 100",
            cancel_label="Cancel",
        )

    def _initiate_agent_registration(self):
        headers = self._auth_headers()
        if not headers:
            show_message_dialog(
                self,
                title="Sign In Required",
                message="Please sign in first to register as an agent.",
                close_label="Close",
            )
            return

        self.dashboard_status = "Starting agent registration..."
        threading.Thread(
            target=self._initiate_agent_registration_worker,
            args=(headers,),
            daemon=True,
        ).start()

    def _initiate_agent_registration_worker(self, headers: dict):
        try:
            result = api_client.request(
                "POST",
                "/agents/register",
                headers=headers,
                timeout=(4, 15),
            )
            payload = result.get("data", {})
            if result.get("ok") and isinstance(payload, dict):
                reference = str(payload.get("reference", "") or "").strip()
                authorization_url = str(payload.get("authorization_url", "") or "").strip()
                message = str(payload.get("message", "") or "").strip()
                Clock.schedule_once(
                    lambda _dt: self._on_agent_registration_started(reference, authorization_url, message)
                )
                return

            detail = self._extract_detail(payload)
            Clock.schedule_once(lambda _dt: self._on_agent_registration_failed(detail))
        except Exception as exc:
            message = sanitize_backend_message(exc)
            Clock.schedule_once(lambda _dt, error=message: self._on_agent_registration_failed(error))

    def _on_agent_registration_started(self, reference: str, authorization_url: str, message: str):
        self._last_agent_reference = reference
        friendly_message = (
            message
            or (
                f"Agent registration initialized. Pay GHS {AGENT_REGISTRATION_FEE_GHS:,.2f} with Paystack in the in-app checkout. "
                "If the window takes a few seconds to appear on a slow device, please wait. "
                "After payment, complete identity verification. An administrator must approve your application before Agent access is enabled."
            )
        )
        self.dashboard_status = "Agent payment initialized. Waiting for confirmation..."
        show_message_dialog(
            self,
            title="Become Agent",
            message=friendly_message,
            close_label="Close",
        )

        if authorization_url:
            warmup_paystack_checkout(delay_seconds=0.0)
            opened_in_app = open_paystack_checkout(authorization_url, title="CYBER CASH Paystack", delay_seconds=0.0)
            opened_in_browser = False
            if not opened_in_app:
                try:
                    opened_in_browser = bool(webbrowser.open(authorization_url, new=2))
                except Exception:
                    opened_in_browser = False
            if not opened_in_app and not opened_in_browser:
                self._show_warning_popup(
                    "Checkout could not open automatically. Keep this reference and try again: "
                    f"{reference or 'pending'}"
                )

        if reference:
            self._start_agent_registration_verification(reference)

    def _start_agent_registration_verification(self, reference: str):
        self._agent_verify_sequence += 1
        verify_sequence = self._agent_verify_sequence
        threading.Thread(
            target=self._poll_agent_registration_worker,
            args=(reference, verify_sequence),
            daemon=True,
        ).start()

    def _poll_agent_registration_worker(self, reference: str, verify_sequence: int):
        headers = self._auth_headers()
        for _ in range(AGENT_VERIFY_MAX_POLLS):
            if verify_sequence != self._agent_verify_sequence:
                return
            try:
                result = api_client.request(
                    "GET",
                    f"/agents/register/verify/{reference}",
                    headers=headers,
                    timeout=(4, 12),
                )
                payload = result.get("data", {})

                if result.get("ok") and isinstance(payload, dict):
                    status_value = str(payload.get("status", "") or "").strip().lower()
                    if status_value in {"active", "pending_kyc", "pending_kyc_review"}:
                        Clock.schedule_once(lambda _dt, p=payload: self._on_agent_registration_success(p))
                        return
                else:
                    detail = self._extract_detail(payload)
                    detail_lc = str(detail or "").lower()
                    if (
                        "pending" not in detail_lc
                        and "processing" not in detail_lc
                        and "queued" not in detail_lc
                        and "abandoned" not in detail_lc
                    ):
                        Clock.schedule_once(lambda _dt, d=detail: self._on_agent_registration_failed(d))
                        return
            except Exception:
                pass

            time.sleep(AGENT_VERIFY_POLL_INTERVAL_SECONDS)

        if verify_sequence == self._agent_verify_sequence:
            Clock.schedule_once(lambda _dt: self._on_agent_registration_timeout(reference))

    def _on_agent_registration_success(self, payload: dict):
        status_value = str(payload.get("status", "") or "").strip().lower()
        if status_value == "active":
            self.is_agent_valid = True
            self.agent_quick_label = "Agent Dashboard"
            self.dashboard_status = "Agent status confirmed. Opening Agent Dashboard..."
            show_message_dialog(self, title="Agent Approved", message="Your Agent account is active. You can now open the Agent Dashboard.", close_label="Open Dashboard", on_close=self._open_agent_dashboard)
            self.load_dashboard_data()
            return
        self.is_agent_valid = False
        self.agent_quick_label = "Become Agent"
        self.dashboard_status = "Payment confirmed. Identity verification is required."
        show_message_dialog(
            self,
            title="Payment Confirmed",
            message="Your registration payment is confirmed. Submit your identity documents from Settings > Security. Agent access will be enabled after administrator review.",
            close_label="Verify Identity",
            on_close=lambda: self._go_to_screen("agent_kyc"),
        )
        self.load_dashboard_data()

    def _open_agent_dashboard(self):
        self._go_to_screen("agent")

    def _on_agent_registration_failed(self, detail: str):
        detail_text = str(detail or "")
        detail_lc = detail_text.lower()
        if "already an active agent" in detail_lc:
            self.is_agent_valid = True
            self.agent_quick_label = "Agent Dashboard"
            self._open_agent_dashboard()
            return
        if "already an agent" in detail_lc:
            self._verify_existing_agent_status()
            return
        friendly = self._friendly_agent_error(detail)
        self.dashboard_status = "Agent registration failed."
        show_message_dialog(
            self,
            title="Registration Failed",
            message=friendly,
            close_label="Close",
        )

    def _verify_existing_agent_status(self):
        headers = self._auth_headers()
        if not headers:
            show_message_dialog(
                self,
                title="Sign In Required",
                message="Please sign in again to confirm your agent status.",
                close_label="Close",
            )
            return

        self.dashboard_status = "Checking agent status..."
        threading.Thread(
            target=self._verify_existing_agent_status_worker,
            args=(headers,),
            daemon=True,
        ).start()

    def _verify_existing_agent_status_worker(self, headers: dict):
        status_value = ""
        error_text = ""
        try:
            result = api_client.get("/agents/me", headers=headers, timeout=(4, 10))
            payload = result.get("data", {})
            if result.get("ok") and isinstance(payload, dict):
                status_value = str(payload.get("status", "") or "").strip().lower()
            else:
                error_text = self._extract_detail(payload) or "Unable to load agent profile."
        except Exception as exc:
            error_text = sanitize_backend_message(exc) or "Unable to load agent profile."

        Clock.schedule_once(
            lambda _dt: self._apply_verified_agent_status(status_value, error_text)
        )

    def _apply_verified_agent_status(self, status_value: str, error_text: str):
        if status_value == "active":
            self.is_agent_valid = True
            self.agent_quick_label = "Agent Dashboard"
            self.dashboard_status = "Agent status confirmed. Opening Agent Dashboard..."
            self._open_agent_dashboard()
            return

        self.is_agent_valid = False
        self.agent_quick_label = "Become Agent"
        if status_value in {"pending_kyc", "pending_kyc_review"}:
            message = "Your registration payment is confirmed. Submit your identity details in Settings > Security. Agent access begins after administrator approval."
            self.dashboard_status = "Identity verification required."
        elif status_value == "pending":
            message = "Your agent registration is pending. Complete the Paystack payment to continue."
            self.dashboard_status = "Agent registration pending."
        elif status_value:
            readable = status_value.replace("_", " ")
            message = f"Your agent status is {readable}. Please contact support if you need help activating."
            self.dashboard_status = "Agent registration not active."
        else:
            message = error_text or "Unable to confirm agent status right now."
            self.dashboard_status = "Agent status check failed."

        show_message_dialog(
            self,
            title="Agent Status",
            message=message,
            close_label="Close",
        )

    def _on_agent_registration_timeout(self, reference: str):
        self.dashboard_status = "Agent payment still processing."
        show_message_dialog(
            self,
            title="Still Processing",
            message=(
                "Your Paystack payment is still processing.\n"
                f"Reference: {reference}\n"
                "Please wait a moment and check your agent status again."
            ),
            close_label="Check Status",
            on_close=self._verify_existing_agent_status,
        )

    def _close_more_actions_dialog(self, *_args):
        dialog = getattr(self, "_more_actions_dialog", None)
        if dialog is not None:
            try:
                dialog.dismiss()
            except Exception:
                pass
        self._more_actions_dialog = None

    def _navigate_more_action(self, screen_name: str):
        self._close_more_actions_dialog()
        app = MDApp.get_running_app()
        opened = False
        if app is not None and hasattr(app, "go_to_screen"):
            opened = bool(app.go_to_screen(screen_name, fallback="", transition_style="fade"))
        elif self.manager is not None and self.manager.has_screen(screen_name):
            self.manager.current = screen_name
            opened = True
        if not opened:
            labels = {
                "airtime": "Airtime",
                "data_bundle": "Data Bundle",
                "airtime_2_cash": "Airtime2Cash",
                "pay_bills": "Pay Bills",
            }
            label = labels.get(screen_name, "This service")
            show_app_snackbar(f"{label} could not open. Please try again.")
        return opened

    def _open_btc_action(self):
        self._close_more_actions_dialog()
        if self._go_to_screen("btc"):
            return
        show_message_dialog(
            self,
            title="BTC",
            message=(
                "BTC center is being finalized. "
                "You can continue using Wallet and Transactions while BTC UI is completed."
            ),
            close_label="Close",
        )

    def open_more_popup(self):
        self.open_more_actions()

    def open_more_actions(self):
        self._close_more_actions_dialog()

        app = MDApp.get_running_app()
        self.is_admin_user = self._has_admin_access()
        layout_scale = float(self.layout_scale or 1.0)
        text_scale = float(self.text_scale or 1.0)
        icon_scale = float(self.icon_scale or 1.0)
        compact_mode = Window.size[0] < 360

        menu_content = MDBoxLayout(
            orientation="vertical",
            spacing=dp(10 * layout_scale),
            adaptive_height=True,
            padding=[dp(2), dp(4), dp(2), 0],
        )
        menu_content.add_widget(
            MDLabel(
                text="Choose a service",
                adaptive_height=True,
                font_style="Title",
                font_name=FONT_SEMIBOLD,
                font_size=sp(15 * text_scale),
                bold=True,
                theme_text_color="Custom",
                text_color=app.ui_text_primary,
            )
        )
        menu_content.add_widget(
            MDLabel(
                text="Airtime, data bundles, Airtime2Cash, bills, BTC, and agent services.",
                adaptive_height=True,
                font_style="Body",
                font_name=FONT_REGULAR,
                font_size=sp(11.5 * text_scale),
                theme_text_color="Custom",
                text_color=app.ui_text_secondary,
            )
        )

        grid = GridLayout(
            cols=1 if compact_mode else 2,
            spacing=dp(10 * layout_scale),
            size_hint_y=None,
        )
        grid.bind(minimum_height=grid.setter("height"))
        grid.row_default_height = dp(114 * layout_scale)
        grid.row_force_default = True

        def add_action_card(
            label: str,
            subtitle: str,
            icon_name: str,
            icon_color: list[float],
            card_bg: list[float],
            card_line: list[float],
            handler,
        ) -> None:
            def _select(*_args):
                handler()

            card = MDCard(
                size_hint=(1, None),
                height=dp(114 * layout_scale),
                radius=[dp(16 * layout_scale)],
                md_bg_color=card_bg,
                line_color=card_line,
                padding=[dp(8 * layout_scale)] * 4,
                elevation=0,
                ripple_behavior=True,
            )
            card.bind(on_release=_select)

            content = MDBoxLayout(orientation="vertical", spacing=dp(3 * layout_scale))
            icon = MDIcon(
                icon=icon_name,
                size_hint=(None, None),
                size=(dp(36 * layout_scale), dp(36 * layout_scale)),
                pos_hint={"center_x": 0.5},
                theme_text_color="Custom",
                text_color=icon_color,
                font_size=sp(30 * icon_scale),
            )
            content.add_widget(icon)
            content.add_widget(
                MDLabel(
                    text=label,
                    adaptive_height=True,
                    halign="center",
                    font_style="Title",
                    font_name=FONT_SEMIBOLD,
                    font_size=sp(13 * text_scale),
                    bold=True,
                    theme_text_color="Custom",
                    text_color=app.ui_text_primary,
                    shorten=True,
                    shorten_from="right",
                )
            )
            content.add_widget(
                MDLabel(
                    text=subtitle,
                    adaptive_height=True,
                    halign="center",
                    font_style="Body",
                    font_name=FONT_REGULAR,
                    font_size=sp(10.5 * text_scale),
                    theme_text_color="Custom",
                    text_color=app.ui_text_secondary,
                    shorten=True,
                    shorten_from="right",
                )
            )
            card.add_widget(content)
            grid.add_widget(card)

        def _open_agent_flow():
            self._close_more_actions_dialog()
            if self.is_agent_valid:
                self._navigate_more_action("agent")
                return
            self._confirm_become_agent()

        agent_label = "Agent Dashboard" if self.is_agent_valid else "Become Agent"
        agent_hint = (
            "Open your Agent Dashboard"
            if self.is_agent_valid
            else f"Pay GHS {AGENT_REGISTRATION_FEE_GHS:,.0f} with Paystack"
        )

        add_action_card(
            "Airtime",
            "Top up any network",
            "cellphone",
            list(app.gold),
            list(app.ui_surface_soft),
            [0.31, 0.48, 0.41, 0.42],
            lambda: self._navigate_more_action("airtime"),
        )
        add_action_card(
            "Data Bundle",
            "Buy data bundles",
            "wifi",
            list(app.emerald),
            list(app.ui_surface_soft),
            [0.35, 0.50, 0.41, 0.42],
            lambda: self._navigate_more_action("data_bundle"),
        )
        add_action_card(
            "Airtime2Cash",
            "Convert airtime to wallet cash",
            "cash-multiple",
            list(app.emerald),
            list(app.ui_surface_soft),
            [0.35, 0.50, 0.41, 0.42],
            lambda: self._navigate_more_action("airtime_2_cash"),
        )
        add_action_card(
            "Pay Bills",
            "Pay utilities and invoices",
            "file-document-outline",
            list(app.gold),
            list(app.ui_surface_soft),
            [0.53, 0.41, 0.23, 0.40],
            lambda: self._navigate_more_action("pay_bills"),
        )
        add_action_card(
            "BTC",
            "Open BTC center",
            "bitcoin",
            [0.97, 0.68, 0.15, 1],
            list(app.ui_glass),
            [0.53, 0.41, 0.23, 0.40],
            self._open_btc_action,
        )
        add_action_card(
            agent_label,
            agent_hint,
            "account-tie",
            list(app.gold),
            list(app.ui_surface),
            [0.20, 0.23, 0.28, 0.62],
            _open_agent_flow,
        )

        if self.is_admin_user:
            add_action_card(
                "Admin Dashboard",
                "Open administrator tools",
                "shield-account",
                list(app.gold),
                list(app.ui_surface),
                [0.53, 0.41, 0.23, 0.58],
                lambda: self._navigate_more_action("admin_dashboard"),
            )

        menu_content.add_widget(grid)

        dialog = show_custom_dialog(
            self,
            title="More",
            content_cls=menu_content,
            close_label="Close",
            auto_dismiss=True,
        )
        dialog.bind(on_dismiss=lambda *_args: setattr(self, "_more_actions_dialog", None))
        self._more_actions_dialog = dialog

    def show_notifications(self):
        self._go_to_screen("notifications")


Builder.load_string(KV)
