import json
import math
import uuid
from datetime import datetime
from threading import Thread

from kivy.clock import Clock
from kivy.lang import Builder
from kivy.properties import BooleanProperty, StringProperty

from core.screen_actions import ActionScreen
from core.popup_manager import show_confirm_dialog

INVESTMENT_MIN_AMOUNT_GHS = 10.0
STANDARD_ANNUAL_RATE_PCT = 12.0
STANDARD_PROFIT_FEE_RATE = 0.10
ALLOWED_INVESTMENT_PERIODS = (7, 14, 30, 60, 90, 180, 365)
DEFAULT_INVESTMENT_PERIOD_DAYS = 30

KV = """
#:import dp kivy.metrics.dp
#:import sp kivy.metrics.sp
#:set BG (0.03, 0.04, 0.06, 1)
#:set SURFACE (0.08, 0.10, 0.14, 0.95)
#:set SURFACE_SOFT (0.12, 0.14, 0.18, 0.95)
#:set GREEN_CARD (0.24, 0.43, 0.34, 0.96)
#:set GOLD (0.94, 0.79, 0.46, 1)
#:set GOLD_SOFT (0.93, 0.77, 0.39, 1)
#:set TEXT_MAIN (0.95, 0.95, 0.95, 1)
#:set TEXT_SUB (0.74, 0.76, 0.80, 1)
<InvestmentScreen>:
    MDBoxLayout:
        orientation: "vertical"

        canvas.before:
            Color:
                rgba: BG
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
                size_hint_y: None
                height: self.minimum_height
                padding: [dp(16 * root.layout_scale), dp(16 * root.layout_scale), dp(16 * root.layout_scale), dp(18 * root.layout_scale)]
                spacing: dp(10 * root.layout_scale)

                MDBoxLayout:
                    size_hint_y: None
                    height: dp(50 * root.layout_scale)

                    MDLabel:
                        text: "Investments"
                        font_style: "Title"
                        font_size: sp(22 * root.text_scale)
                        bold: True
                        theme_text_color: "Custom"
                        text_color: GOLD

                    MDTextButton:
                        text: "Back"
                        theme_text_color: "Custom"
                        text_color: GOLD
                        on_release: root.go_back()

                MDCard:
                    radius: [dp(22 * root.layout_scale)]
                    md_bg_color: GREEN_CARD
                    elevation: 0
                    size_hint_y: None
                    height: dp(140 * root.layout_scale)
                    padding: [dp(14 * root.layout_scale)] * 4

                    MDBoxLayout:
                        orientation: "vertical"
                        spacing: dp(4 * root.layout_scale)

                        MDLabel:
                            text: "Main Balance"
                            theme_text_color: "Custom"
                            text_color: TEXT_MAIN

                        MDLabel:
                            text: root.main_balance_display
                            font_style: "Headline"
                            bold: True
                            theme_text_color: "Custom"
                            text_color: GOLD
                            font_size: sp(28 * root.text_scale)

                        MDLabel:
                            text: root.lock_note_text
                            theme_text_color: "Custom"
                            text_color: 0.80, 0.92, 0.80, 1
                            font_size: sp(12 * root.text_scale)

                MDCard:
                    radius: [dp(20 * root.layout_scale)]
                    md_bg_color: SURFACE
                    elevation: 0
                    padding: [dp(14 * root.layout_scale)] * 4
                    adaptive_height: True

                    MDBoxLayout:
                        orientation: "vertical"
                        spacing: dp(10 * root.layout_scale)
                        adaptive_height: True

                        MDLabel:
                            text: "Invest Main Balance"
                            bold: True
                            theme_text_color: "Custom"
                            text_color: GOLD

                        MDLabel:
                            text: "Minimum GHS 10.00. Standard annual rate is 12% with a 10% fee on gross profit."
                            theme_text_color: "Custom"
                            text_color: TEXT_SUB
                            font_size: sp(12 * root.text_scale)
                            adaptive_height: True

                        MDTextField:
                            id: invest_amount
                            hint_text: "Amount to invest"
                            mode: "rectangle"
                            input_filter: "float"
                            on_text: root.update_projection(self.text)

                        MDTextField:
                            id: investment_pin
                            hint_text: "4-digit transaction PIN"
                            mode: "rectangle"
                            password: True
                            input_filter: "int"
                            max_text_length: 4

                        MDLabel:
                            text: "After you review the terms, we’ll email you a one-time code."
                            theme_text_color: "Custom"
                            text_color: TEXT_SUB
                            font_size: sp(11 * root.text_scale)
                            adaptive_height: True

                        MDTextField:
                            id: investment_otp
                            hint_text: "6-digit email code"
                            mode: "rectangle"
                            input_filter: "int"
                            max_text_length: 6
                            size_hint_y: None
                            opacity: 1 if root.investment_otp_required else 0
                            height: dp(56 * root.layout_scale) if root.investment_otp_required else 0
                            disabled: not root.investment_otp_required

                        MDTextButton:
                            text: "Resend email code"
                            size_hint_y: None
                            theme_text_color: "Custom"
                            text_color: GOLD
                            opacity: 1 if root.investment_otp_required else 0
                            height: dp(36 * root.layout_scale) if root.investment_otp_required else 0
                            disabled: not root.investment_otp_required or root.investment_busy
                            on_release: root.resend_investment_otp()

                        MDLabel:
                            text: "Choose Investment Period"
                            theme_text_color: "Custom"
                            text_color: TEXT_MAIN
                            bold: True
                            font_size: sp(12 * root.text_scale)
                            adaptive_height: True

                        MDGridLayout:
                            cols: 2 if root.compact_mode else 4
                            spacing: dp(6 * root.layout_scale)
                            size_hint_y: None
                            height: self.minimum_height

                            MDRaisedButton:
                                text: "7D"
                                md_bg_color: GOLD_SOFT if root.selected_duration_text == "7" else SURFACE_SOFT
                                text_color: BG if root.selected_duration_text == "7" else TEXT_MAIN
                                size_hint_y: None
                                height: dp(42 * root.layout_scale)
                                on_release: root.set_duration(7)
                            MDRaisedButton:
                                text: "14D"
                                md_bg_color: GOLD_SOFT if root.selected_duration_text == "14" else SURFACE_SOFT
                                text_color: BG if root.selected_duration_text == "14" else TEXT_MAIN
                                size_hint_y: None
                                height: dp(42 * root.layout_scale)
                                on_release: root.set_duration(14)
                            MDRaisedButton:
                                text: "30D"
                                md_bg_color: GOLD_SOFT if root.selected_duration_text == "30" else SURFACE_SOFT
                                text_color: BG if root.selected_duration_text == "30" else TEXT_MAIN
                                size_hint_y: None
                                height: dp(42 * root.layout_scale)
                                on_release: root.set_duration(30)
                            MDRaisedButton:
                                text: "60D"
                                md_bg_color: GOLD_SOFT if root.selected_duration_text == "60" else SURFACE_SOFT
                                text_color: BG if root.selected_duration_text == "60" else TEXT_MAIN
                                size_hint_y: None
                                height: dp(42 * root.layout_scale)
                                on_release: root.set_duration(60)
                            MDRaisedButton:
                                text: "90D"
                                md_bg_color: GOLD_SOFT if root.selected_duration_text == "90" else SURFACE_SOFT
                                text_color: BG if root.selected_duration_text == "90" else TEXT_MAIN
                                size_hint_y: None
                                height: dp(42 * root.layout_scale)
                                on_release: root.set_duration(90)
                            MDRaisedButton:
                                text: "180D"
                                md_bg_color: GOLD_SOFT if root.selected_duration_text == "180" else SURFACE_SOFT
                                text_color: BG if root.selected_duration_text == "180" else TEXT_MAIN
                                size_hint_y: None
                                height: dp(42 * root.layout_scale)
                                on_release: root.set_duration(180)
                            MDRaisedButton:
                                text: "365D"
                                md_bg_color: GOLD_SOFT if root.selected_duration_text == "365" else SURFACE_SOFT
                                text_color: BG if root.selected_duration_text == "365" else TEXT_MAIN
                                size_hint_y: None
                                height: dp(42 * root.layout_scale)
                                on_release: root.set_duration(365)

                        MDLabel:
                            text: "Selected period: " + root.selected_duration_text + " days"
                            theme_text_color: "Custom"
                            text_color: GOLD
                            font_size: sp(12 * root.text_scale)
                            adaptive_height: True

                        MDLabel:
                            text: root.projection_text
                            theme_text_color: "Custom"
                            text_color: TEXT_SUB
                            font_size: sp(12 * root.text_scale)
                            adaptive_height: True

                        MDRaisedButton:
                            id: invest_button
                            text: root.investment_button_text
                            disabled: root.investment_busy
                            md_bg_color: GOLD_SOFT
                            text_color: BG
                            size_hint_y: None
                            height: dp(48 * root.layout_scale)
                            on_release: root.create_investment()

                MDCard:
                    radius: [dp(20 * root.layout_scale)]
                    md_bg_color: SURFACE
                    elevation: 0
                    padding: [dp(14 * root.layout_scale)] * 4
                    adaptive_height: True

                    MDBoxLayout:
                        orientation: "vertical"
                        spacing: dp(8 * root.layout_scale)
                        adaptive_height: True

                        MDLabel:
                            text: "Unlock Matured Investment"
                            bold: True
                            theme_text_color: "Custom"
                            text_color: GOLD

                        MDTextField:
                            id: payout_id
                            hint_text: "Investment ID"
                            mode: "rectangle"
                            input_filter: "int"

                        MDTextField:
                            id: payout_pin
                            hint_text: "4-digit transaction PIN"
                            mode: "rectangle"
                            password: True
                            input_filter: "int"
                            max_text_length: 4

                        MDGridLayout:
                            cols: 1 if root.compact_mode else 2
                            spacing: dp(8 * root.layout_scale)
                            adaptive_height: True
                            size_hint_y: None
                            height: self.minimum_height

                            MDRaisedButton:
                                id: load_active_button
                                text: root.active_load_button_text
                                disabled: root.active_load_busy
                                size_hint_y: None
                                height: dp(46 * root.layout_scale)
                                on_release: root.load_last_active_investment()

                            MDRaisedButton:
                                id: payout_button
                                text: root.payout_button_text
                                disabled: root.payout_busy
                                size_hint_y: None
                                height: dp(46 * root.layout_scale)
                                on_release: root.payout_investment()

                MDLabel:
                    text: root.investment_summary
                    theme_text_color: "Custom"
                    text_color: TEXT_SUB
                    adaptive_height: True

                MDLabel:
                    text: root.feedback_text
                    theme_text_color: "Custom"
                    text_color: root.feedback_color
                    adaptive_height: True

                Widget:
                    size_hint_y: None
                    height: dp(8 * root.layout_scale)

        BottomNavBar:
            nav_variant: "default"
            active_target: ""
            layout_scale: root.layout_scale
            text_scale: root.text_scale
            icon_scale: root.icon_scale
"""


class InvestmentScreen(ActionScreen):
    investment_summary = StringProperty("No active investment loaded.")
    main_balance_display = StringProperty("Loading balance...")
    investment_busy = BooleanProperty(False)
    investment_otp_required = BooleanProperty(False)
    payout_busy = BooleanProperty(False)
    active_load_busy = BooleanProperty(False)
    investment_button_text = StringProperty("Invest Now")
    payout_button_text = StringProperty("Payout")
    active_load_button_text = StringProperty("Load Active")
    selected_duration_text = StringProperty(str(DEFAULT_INVESTMENT_PERIOD_DAYS))
    projection_text = StringProperty("Enter amount and pick a period to preview your standard profit.")
    lock_note_text = StringProperty(
        "Investments use your main balance and stay locked until the selected period ends."
    )
    _investment_busy = False
    _payout_busy = False
    _active_investment_amount = 0.0
    _pending_investment_request_id = ""
    _pending_investment_terms = None
    _pending_investment_pin = ""

    def on_pre_enter(self):
        if self.selected_duration_text not in {str(item) for item in ALLOWED_INVESTMENT_PERIODS}:
            self.selected_duration_text = str(DEFAULT_INVESTMENT_PERIOD_DAYS)
        self.load_wallet_balance(notify=False)
        self.update_projection()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Keep request state per screen instance so multiple navigation mounts
        # cannot share locks or accidentally submit a second transaction.
        self._investment_busy = False
        self._payout_busy = False
        self._wallet_load_in_progress = False
        self._investment_history_load_in_progress = False

    def on_pre_leave(self, *_args):
        for field_name in ("investment_pin", "investment_otp", "payout_pin"):
            field = self.ids.get(field_name)
            if field is not None:
                field.text = ""
        self._pending_investment_pin = ""
        self.investment_otp_required = False
        parent_handler = getattr(super(), "on_pre_leave", None)
        if callable(parent_handler):
            parent_handler(*_args)

    @staticmethod
    def _parse_float(raw: str) -> float:
        try:
            value = float(str(raw or "").strip())
            return value if math.isfinite(value) else 0.0
        except Exception:
            return 0.0

    @staticmethod
    def _parse_int(raw: str) -> int:
        try:
            return int(str(raw or "").strip())
        except Exception:
            return 0

    @staticmethod
    def _parse_metadata(raw_meta: object) -> dict:
        if isinstance(raw_meta, dict):
            return raw_meta
        if isinstance(raw_meta, str) and raw_meta.strip():
            try:
                parsed = json.loads(raw_meta)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                return {}
        return {}

    @staticmethod
    def _format_date_short(iso_value: str) -> str:
        raw = str(iso_value or "").strip()
        if not raw:
            return "N/A"
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return dt.strftime("%d %b %Y")
        except Exception:
            return raw[:10]

    def _selected_duration_days(self) -> int:
        selected = self._parse_int(self.selected_duration_text)
        if selected not in ALLOWED_INVESTMENT_PERIODS:
            return DEFAULT_INVESTMENT_PERIOD_DAYS
        return selected

    def load_wallet_balance(self, notify: bool = True):
        if self._wallet_load_in_progress:
            return
        self._wallet_load_in_progress = True
        self.main_balance_display = "Loading balance..."
        try:
            Thread(target=self._load_wallet_balance_worker, args=(bool(notify),), daemon=True).start()
        except Exception:
            self._wallet_load_in_progress = False
            self.main_balance_display = "Balance unavailable"
            message = "We could not load your balance right now. Please try again."
            self._set_feedback(message, "error")
            self._show_popup("Balance unavailable", message)

    def _load_wallet_balance_worker(self, notify: bool):
        try:
            result = self._request("GET", "/wallet/me")
        except Exception as exc:
            result = (False, {"detail": str(exc) or "Unable to load main balance."})
        Clock.schedule_once(lambda _dt, response=result, should_notify=notify: self._finish_wallet_balance_load(response, should_notify), 0)

    def _finish_wallet_balance_load(self, result, notify: bool):
        self._wallet_load_in_progress = False
        ok, payload = result
        if ok and isinstance(payload, dict):
            try:
                balance = float(payload.get("balance", 0.0) or 0.0)
                if balance >= 0 and balance < float("inf"):
                    self.main_balance_display = f"GHS {balance:,.2f}"
                    if notify:
                        self._set_feedback("Main balance updated.", "success")
                    return
            except (TypeError, ValueError, OverflowError):
                pass

        detail = self._extract_detail(payload) or "Unable to load main balance."
        self.main_balance_display = "Balance unavailable"
        self._set_feedback(detail, "error")
        if notify:
            self._show_popup("Balance Sync Error", detail)

    def set_duration(self, days: int):
        selected = int(days or 0)
        if selected not in ALLOWED_INVESTMENT_PERIODS:
            allowed_text = ", ".join(str(item) for item in ALLOWED_INVESTMENT_PERIODS)
            self._set_feedback(f"Unsupported period. Choose: {allowed_text} days.", "error")
            return
        self.selected_duration_text = str(selected)
        self.update_projection()

    def update_projection(self, *_args):
        amount = self._parse_float(self.ids.invest_amount.text if "invest_amount" in self.ids else "")
        duration = self._selected_duration_days()

        if amount < INVESTMENT_MIN_AMOUNT_GHS:
            self.projection_text = (
                "Enter at least GHS 10.00 to preview projected gross profit, 10% profit fee, "
                "and net profit at maturity."
            )
            return

        gross_profit = round(amount * (STANDARD_ANNUAL_RATE_PCT / 100.0) * (duration / 365.0), 2)
        profit_fee = round(gross_profit * STANDARD_PROFIT_FEE_RATE, 2)
        net_profit = round(gross_profit - profit_fee, 2)
        self.projection_text = (
            f"{duration} days at {STANDARD_ANNUAL_RATE_PCT:.0f}% p.a.: "
            f"Gross GHS {gross_profit:,.2f} | "
            f"Fee (10%) GHS {profit_fee:,.2f} | "
            f"Net GHS {net_profit:,.2f}."
        )

    def create_investment(self):
        amount = self._parse_float(self.ids.invest_amount.text)
        duration = self._selected_duration_days()
        pin = self._pending_investment_pin if self.investment_otp_required else str(self.ids.investment_pin.text or "").strip()

        if amount < INVESTMENT_MIN_AMOUNT_GHS:
            self._set_feedback("Minimum investment is GHS 10.00.", "error")
            self._show_popup("Invalid Amount", "Please enter an amount from GHS 10.00 or more.")
            return
        if duration not in ALLOWED_INVESTMENT_PERIODS:
            allowed_text = ", ".join(str(item) for item in ALLOWED_INVESTMENT_PERIODS)
            self._set_feedback("Unsupported investment period selected.", "error")
            self._show_popup("Invalid Period", f"Choose one of these periods: {allowed_text} days.")
            return
        if len(pin) != 4 or not pin.isdigit():
            self._set_feedback("Enter your 4-digit transaction PIN to confirm.", "error")
            self._show_popup("PIN Required", "Enter your 4-digit transaction PIN to invest securely.")
            return
        if self._investment_busy:
            return

        terms = (round(float(amount), 2), int(duration))
        if self.investment_otp_required:
            if self._pending_investment_terms != terms or not self._pending_investment_request_id:
                self._set_feedback("Investment details changed after the code was sent.", "warning")
                self._show_popup("Review Investment", "Please review the amount and period, then confirm again to request a fresh code.")
                return
            otp = str(self.ids.investment_otp.text or "").strip()
            if len(otp) != 6 or not otp.isdigit():
                self._set_feedback("Enter the 6-digit code sent to your registered email.", "error")
                self._show_popup("Email Code Required", "Enter the 6-digit investment code from your email to continue.")
                return
            self._submit_investment(amount, duration, self._pending_investment_pin, otp)
            return

        gross_profit = round(amount * (STANDARD_ANNUAL_RATE_PCT / 100.0) * (duration / 365.0), 2)
        profit_fee = round(gross_profit * STANDARD_PROFIT_FEE_RATE, 2)
        net_profit = round(gross_profit - profit_fee, 2)
        confirm_message = (
            f"Invest: GHS {amount:,.2f}\nPeriod: {duration} days\n"
            f"Projected net profit: GHS {net_profit:,.2f}\n"
            f"Profit fee: GHS {profit_fee:,.2f}\n\n"
            "Your principal will be locked until maturity. Returns are projections, not a guarantee."
        )

        def _confirm():
            confirmed_pin = str(self.ids.investment_pin.text or "").strip()
            self._request_investment_otp(amount, duration, confirmed_pin)

        def _cancel():
            self.ids.investment_pin.text = ""

        show_confirm_dialog(
            self,
            title="Confirm Investment",
            message=confirm_message,
            on_confirm=_confirm,
            confirm_label="Invest",
            cancel_label="Review",
            on_cancel=_cancel,
        )

    def _request_investment_otp(self, amount, duration, pin):
        if self._investment_busy:
            return
        terms = (round(float(amount), 2), int(duration))
        if self._pending_investment_request_id and self._pending_investment_terms != terms:
            self.ids.investment_pin.text = ""
            self._set_feedback("A previous investment request is still being confirmed.", "warning")
            self._show_popup(
                "Check Investment Status",
                "Refresh your investments and transaction history before changing the amount or period. This avoids creating a duplicate.",
            )
            return
        if not self._pending_investment_request_id:
            self._pending_investment_request_id = uuid.uuid4().hex
            self._pending_investment_terms = terms
        self._pending_investment_pin = str(pin)
        self._investment_busy = True
        self.investment_busy = True
        self.investment_button_text = "Sending code..."
        self._set_feedback("Sending a secure code to your registered email...", "info")
        try:
            Thread(
                target=self._investment_otp_worker,
                args=(float(amount), int(duration), str(pin), self._pending_investment_request_id),
                daemon=True,
            ).start()
        except Exception:
            self._investment_busy = False
            self.investment_busy = False
            self.investment_button_text = "Invest Now"
            message = "We could not start email verification. Please try again."
            self._set_feedback(message, "error")
            self._show_popup("Code Not Sent", message)

    def _investment_otp_worker(self, amount, duration, pin, request_id):
        try:
            result = self._request(
                "POST",
                "/transactions/investment/otp",
                payload={"amount": amount, "duration_days": duration, "pin": pin, "request_id": request_id},
            )
        except Exception as exc:
            result = (False, {"detail": str(exc) or "Unable to send the investment code."})
        Clock.schedule_once(lambda _dt, response=result: self._finish_investment_otp(response), 0)

    def _finish_investment_otp(self, result):
        self._investment_busy = False
        self.investment_busy = False
        ok, payload = result
        if ok:
            self.investment_otp_required = True
            self.investment_button_text = "Confirm & Invest"
            already_sent = bool(payload.get("already_sent")) if isinstance(payload, dict) else False
            if not already_sent and "investment_pin" in self.ids:
                self.ids.investment_pin.text = ""
            if not already_sent and "investment_otp" in self.ids:
                self.ids.investment_otp.text = ""
            message = (
                "A code is already active. Check your inbox or use Resend email code after it expires."
                if already_sent
                else "We sent a 6-digit code to your registered email. It expires in 2 minutes."
            )
            self._set_feedback(message, "success")
            self._show_popup("Check Your Email", message + " Enter the code here to complete your investment.")
            return
        self.investment_button_text = "Invest Now"
        self._pending_investment_pin = ""
        detail = self._extract_detail(payload) or "Unable to send the investment code. Please try again."
        self._set_feedback(detail, "error")
        self._show_popup("Code Not Sent", detail)

    def resend_investment_otp(self):
        if self._investment_busy or not self.investment_otp_required:
            return
        amount = self._parse_float(self.ids.invest_amount.text)
        duration = self._selected_duration_days()
        if self._pending_investment_terms != (round(float(amount), 2), int(duration)):
            self._show_popup("Review Investment", "The amount or period changed. Return to the confirmed details or start a new investment request.")
            return
        self._request_investment_otp(amount, duration, self._pending_investment_pin)

    def _submit_investment(self, amount, duration, pin, otp):
        if self._investment_busy:
            return
        terms = (round(float(amount), 2), int(duration))
        if self._pending_investment_terms != terms or not self._pending_investment_request_id:
            self._set_feedback("Investment details changed after the code was sent.", "warning")
            self._show_popup("Review Investment", "Please review the amount and period, then confirm again to request a fresh code.")
            return
        self._investment_busy = True
        self.investment_busy = True
        self.investment_button_text = "Please wait..."
        button = self.ids.get("invest_button")
        if button is not None:
            button.disabled = True
        self._set_feedback("Verifying your code and creating the investment...", "info")
        request_id = self._pending_investment_request_id
        try:
            Thread(
                target=self._create_investment_worker,
                args=(float(amount), int(duration), str(pin), str(otp), request_id),
                daemon=True,
            ).start()
        except Exception:
            self._investment_busy = False
            self.investment_busy = False
            self.investment_button_text = "Invest Now"
            self._pending_investment_request_id = ""
            self._pending_investment_terms = None
            if "investment_pin" in self.ids:
                self.ids.investment_pin.text = ""
            message = "We could not start the investment request. Please try again."
            self._set_feedback(message, "error")
            self._show_popup("Investment not started", message)

    def _create_investment_worker(self, amount, duration, pin, otp, request_id):
        try:
            result = self._request(
                "POST",
                "/transactions/investment/create",
                payload={
                    "amount": amount,
                    "duration_days": duration,
                    "pin": pin,
                    "otp": otp,
                    "request_id": request_id,
                },
            )
        except Exception as exc:
            result = (False, {"detail": str(exc) or "Unable to create investment."})
        Clock.schedule_once(
            lambda _dt, response=result, principal=amount, days=duration: self._finish_investment_request(response, principal, days),
            0,
        )

    def _finish_investment_request(self, result, amount, duration):
        self._investment_busy = False
        self.investment_busy = False
        self.investment_button_text = "Invest Now"
        button = self.ids.get("invest_button")
        if button is not None:
            button.disabled = False
        if "investment_pin" in self.ids:
            self.ids.investment_pin.text = ""
        ok, payload = result
        if ok and isinstance(payload, dict):
            self._pending_investment_request_id = ""
            self._pending_investment_terms = None
            self._pending_investment_pin = ""
            self.investment_otp_required = False
            self.ids.investment_otp.text = ""
            tx_id = int(payload.get("id", 0) or 0)
            metadata = self._parse_metadata(payload.get("metadata_json"))
            projected_fee = float(metadata.get("projected_profit_fee", 0.0) or 0.0)
            projected_net = float(metadata.get("projected_net_profit", 0.0) or 0.0)
            maturity_date = self._format_date_short(str(metadata.get("maturity_at") or ""))

            if tx_id > 0:
                self.ids.payout_id.text = str(tx_id)
            self._active_investment_amount = amount

            result_message = (
                f"Investment created from main balance.\n"
                f"Period: {duration} days\n"
                f"Projected fee (10%): GHS {projected_fee:,.2f}\n"
                f"Projected net profit: GHS {projected_net:,.2f}\n"
                f"Locked until: {maturity_date}"
            )
            self.investment_summary = (
                f"Investment #{tx_id if tx_id > 0 else '-'} | Principal: GHS {amount:,.2f} | "
                f"Period: {duration}D | Locked until {maturity_date}"
            )
            self._set_feedback("Investment created successfully.", "success")
            self._show_popup("Investment Created", result_message)
            self.ids.invest_amount.text = ""
            self.update_projection()
            self.load_wallet_balance(notify=False)
            return

        detail = self._extract_detail(payload) or "Unable to create investment. Please try again."
        status_code = int(payload.get("_status_code", 0) or 0) if isinstance(payload, dict) else 0
        # Keep the idempotency key when delivery is uncertain (timeouts and server
        # errors may happen after the transaction commits). Only definitive client
        # rejections are safe to retry with a fresh key.
        if 400 <= status_code < 500 and status_code not in {400, 408, 409, 425, 429}:
            self._pending_investment_request_id = ""
            self._pending_investment_terms = None
            self._pending_investment_pin = ""
            self.investment_otp_required = False
            self.ids.investment_otp.text = ""
        elif self.investment_otp_required:
            self.investment_button_text = "Confirm & Invest"
        if "locked" in detail.lower():
            detail = "PIN verification is temporarily locked. Please wait a few minutes before trying again."
        elif "pin" in detail.lower():
            detail = "The transaction PIN was not accepted. Check it and try again."
        self._set_feedback(detail, "error")
        self._show_popup("Investment Failed", detail)

    def load_last_active_investment(self):
        if self._investment_history_load_in_progress:
            return
        self._investment_history_load_in_progress = True
        self.active_load_busy = True
        self.active_load_button_text = "Loading..."
        self._set_feedback("Loading active investments...", "info")
        try:
            Thread(target=self._load_active_investment_worker, daemon=True).start()
        except Exception:
            self._investment_history_load_in_progress = False
            self.active_load_busy = False
            self.active_load_button_text = "Load Active"
            message = "We could not load your investment right now. Please try again."
            self._set_feedback(message, "error")
            self._show_popup("Load failed", message)

    def _load_active_investment_worker(self):
        try:
            result = self._request("GET", "/wallet/transactions/me", params={"limit": 100})
        except Exception as exc:
            result = (False, {"detail": str(exc) or "Unable to load investments."})
        Clock.schedule_once(lambda _dt, response=result: self._finish_active_investment_load(response), 0)

    def _finish_active_investment_load(self, result):
        self._investment_history_load_in_progress = False
        self.active_load_busy = False
        self.active_load_button_text = "Load Active"
        ok, payload = result
        if not ok or not isinstance(payload, list):
            detail = self._extract_detail(payload) or "Unable to load investments."
            self._set_feedback(detail, "error")
            self._show_popup("Load Failed", detail)
            return

        active_item = None
        for tx in payload:
            if str(tx.get("type", "")).strip().lower() != "investment_create":
                continue
            metadata = self._parse_metadata(tx.get("metadata_json"))
            status_value = str(metadata.get("investment_status", "active")).strip().lower()
            if status_value == "active":
                active_item = tx
                break

        if not active_item:
            self.investment_summary = "No active investment found."
            self._set_feedback("No active investment found.", "warning")
            self._show_popup(
                "No Active Investment",
                "No active investment was found. Create one from your main balance to view its projected returns.",
            )
            return

        inv_id = int(active_item.get("id", 0) or 0)
        amount = float(active_item.get("amount", 0.0) or 0.0)
        metadata = self._parse_metadata(active_item.get("metadata_json"))
        duration = int(metadata.get("duration_days", DEFAULT_INVESTMENT_PERIOD_DAYS) or DEFAULT_INVESTMENT_PERIOD_DAYS)
        projected_net = float(metadata.get("projected_net_profit", 0.0) or 0.0)
        maturity_date = self._format_date_short(str(metadata.get("maturity_at") or ""))

        self.ids.payout_id.text = str(inv_id)
        self._active_investment_amount = amount
        self.investment_summary = (
            f"Active #{inv_id} | Principal: GHS {amount:,.2f} | Period: {duration}D | "
            f"Projected Net: GHS {projected_net:,.2f} | Locked until {maturity_date}"
        )
        self._set_feedback("Loaded latest active investment.", "success")

    def payout_investment(self):
        if self._payout_busy:
            return
        investment_id = self._parse_int(self.ids.payout_id.text)
        pin = str(self.ids.payout_pin.text or "").strip()
        if investment_id <= 0:
            self._set_feedback("Enter a valid investment ID.", "error")
            self._show_popup("Invalid Investment ID", "Please provide a valid investment ID.")
            return
        if len(pin) != 4 or not pin.isdigit():
            self._set_feedback("Enter your 4-digit transaction PIN to confirm payout.", "error")
            self._show_popup("PIN Required", "Enter your 4-digit transaction PIN to request payout.")
            return

        self._payout_busy = True
        self._submit_payout(investment_id, pin)

    def _submit_payout(self, investment_id, pin):
        # Keep the request lock until the server confirms the payout, preventing duplicate taps.
        self._payout_busy = True
        self.payout_busy = True
        self.payout_button_text = "Please wait..."
        self._set_feedback("Checking maturity and processing payout...", "info")
        try:
            Thread(
                target=self._payout_worker,
                args=(int(investment_id), str(pin)),
                daemon=True,
            ).start()
        except Exception:
            self._payout_busy = False
            self.payout_busy = False
            self.payout_button_text = "Payout"
            if "payout_pin" in self.ids:
                self.ids.payout_pin.text = ""
            message = "We could not start the payout request. Please try again."
            self._set_feedback(message, "error")
            self._show_popup("Payout not started", message)

    def _payout_worker(self, investment_id, pin):
        try:
            result = self._request(
                "POST",
                "/transactions/investment/payout",
                payload={
                    "investment_id": investment_id,
                    "pin": pin,
                },
            )
        except Exception as exc:
            result = (False, {"detail": str(exc) or "Unable to process payout."})
        Clock.schedule_once(lambda _dt, response=result, inv_id=investment_id: self._finish_payout(response, inv_id), 0)

    def _finish_payout(self, result, investment_id):
        self._payout_busy = False
        self.payout_busy = False
        self.payout_button_text = "Payout"
        if "payout_pin" in self.ids:
            self.ids.payout_pin.text = ""
        ok, payload = result
        if ok and isinstance(payload, dict):
            tx_id = int(payload.get("id", 0) or 0)
            principal = float(payload.get("amount", 0.0) or 0.0)
            metadata = self._parse_metadata(payload.get("metadata_json"))
            net_gain = float(metadata.get("gain", 0.0) or 0.0)
            payout_total = principal + net_gain

            msg = (
                f"Investment payout completed.\n"
                f"Principal: GHS {principal:,.2f}\n"
                f"Net profit: GHS {net_gain:,.2f}\n"
                f"Total credited to main balance: GHS {payout_total:,.2f}"
            )
            if tx_id > 0:
                msg = f"{msg}\nPayout Tx: #{tx_id}"

            self.investment_summary = (
                f"Payout completed for investment #{investment_id}. "
                f"Total credited: GHS {payout_total:,.2f}"
            )
            self._set_feedback("Payout successful.", "success")
            self._show_popup("Payout Successful", msg)
            self.load_wallet_balance(notify=False)
            return

        detail = self._extract_detail(payload) or "Unable to process payout."
        detail_lower = detail.lower()
        if "not yet mature" in detail_lower:
            self._set_feedback("Investment is still locked until maturity.", "warning")
            self._show_popup("Still Locked", detail)
            return

        self._set_feedback(detail, "error")
        self._show_popup("Payout Failed", detail)


Builder.load_string(KV)
