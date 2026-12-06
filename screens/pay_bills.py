from __future__ import annotations

import uuid

from kivy.clock import Clock
from kivy.lang import Builder
from kivy.properties import BooleanProperty, StringProperty

from core.screen_actions import ActionScreen


KV = """
#:import dp kivy.metrics.dp
#:import sp kivy.metrics.sp
#:set BG (0.03, 0.04, 0.06, 1)
#:set SURFACE (0.08, 0.10, 0.14, 0.95)
#:set GOLD (0.94, 0.79, 0.46, 1)
#:set GOLD_SOFT (0.93, 0.77, 0.39, 1)
#:set TEXT_MAIN (0.95, 0.95, 0.95, 1)
#:set TEXT_SUB (0.74, 0.76, 0.80, 1)
<PayBillsScreen>:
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
                        text: "Pay Bills"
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

                MDLabel:
                    text: "Send a bill request for manual processing."
                    theme_text_color: "Custom"
                    text_color: TEXT_SUB
                    font_size: sp(12.5 * root.text_scale)
                    adaptive_height: True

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
                            text: "Biller name"
                            theme_text_color: "Custom"
                            text_color: TEXT_MAIN
                            font_size: sp(13 * root.text_scale)
                        MDTextField:
                            id: biller_input
                            hint_text: "e.g. ECG, GWCL, DSTV"
                            mode: "rectangle"
                            disabled: root.submitting

                        MDLabel:
                            text: "Account or meter number"
                            theme_text_color: "Custom"
                            text_color: TEXT_MAIN
                            font_size: sp(13 * root.text_scale)
                        MDTextField:
                            id: account_input
                            hint_text: "Account or meter number"
                            mode: "rectangle"
                            disabled: root.submitting

                        MDLabel:
                            text: "Amount"
                            theme_text_color: "Custom"
                            text_color: TEXT_MAIN
                            font_size: sp(13 * root.text_scale)
                        MDTextField:
                            id: amount_input
                            hint_text: "Amount in GHS"
                            mode: "rectangle"
                            input_filter: "float"
                            disabled: root.submitting

                        MDLabel:
                            text: "Reference (optional)"
                            theme_text_color: "Custom"
                            text_color: TEXT_MAIN
                            font_size: sp(13 * root.text_scale)
                        MDTextField:
                            id: reference_input
                            hint_text: "Invoice or payment note"
                            mode: "rectangle"
                            disabled: root.submitting

                        MDFillRoundFlatIconButton:
                            text: "Submitting…" if root.submitting else "Submit Bill Request"
                            icon: "file-send-outline"
                            md_bg_color: GOLD_SOFT
                            text_color: BG
                            disabled: root.submitting
                            size_hint_y: None
                            height: dp(52 * root.layout_scale)
                            on_release: root.submit_bill_payment()

                        MDLabel:
                            text: root.bill_hint
                            theme_text_color: "Custom"
                            text_color: TEXT_SUB
                            font_size: sp(11 * root.text_scale)
                            adaptive_height: True

                MDLabel:
                    text: root.feedback_text
                    theme_text_color: "Custom"
                    text_color: root.feedback_color
                    adaptive_height: True

                Widget:
                    size_hint_y: None
                    height: dp(16 * root.layout_scale)

        BottomNavBar:
            nav_variant: "default"
            active_target: ""
            layout_scale: root.layout_scale
            text_scale: root.text_scale
            icon_scale: root.icon_scale
            bar_color: app.ui_surface
            active_color: app.gold
            inactive_color: app.ui_text_secondary
"""


class PayBillsScreen(ActionScreen):
    bill_hint = StringProperty(
        "Your request is emailed to our team. The amount is reserved while it is manually processed."
    )
    submitting = BooleanProperty(False)
    _order_request_key = StringProperty("")

    def on_pre_enter(self, *_args):
        if not self._order_request_key:
            self._order_request_key = uuid.uuid4().hex

    def on_leave(self, *_args):
        parent_on_leave = getattr(super(), "on_leave", None)
        if callable(parent_on_leave):
            parent_on_leave(*_args)
        self.submitting = False

    def pull_to_refresh(self):
        if not self.submitting:
            self._set_feedback("Review your bill details before submitting.", "info")

    def submit_bill_payment(self) -> None:
        if self.submitting:
            return
        biller = str(self.ids.get("biller_input").text if self.ids.get("biller_input") else "").strip()
        account = str(self.ids.get("account_input").text if self.ids.get("account_input") else "").strip()
        raw_amount = str(self.ids.get("amount_input").text if self.ids.get("amount_input") else "").strip()
        reference = str(self.ids.get("reference_input").text if self.ids.get("reference_input") else "").strip()

        try:
            amount = round(float(raw_amount.replace(",", "")), 2) if raw_amount else 0.0
        except (TypeError, ValueError):
            amount = 0.0

        if not biller or not account:
            self._set_feedback("Enter the biller and account or meter number.", "error")
            self._show_popup("Bill details needed", "Enter the biller and account or meter number to continue.")
            return
        if len(biller) > 80 or len(account) > 80 or len(reference) > 120:
            self._set_feedback("One of the details is too long. Please shorten it.", "error")
            self._show_popup("Check bill details", "Please shorten the biller, account, or reference text and try again.")
            return
        if amount <= 0:
            self._set_feedback("Enter a valid amount greater than GHS 0.00.", "error")
            self._show_popup("Invalid amount", "Enter a valid bill amount to continue.")
            return

        if not self._order_request_key:
            self._order_request_key = uuid.uuid4().hex
        self.submitting = True
        self._set_feedback("Sending your bill request securely…", "info")
        try:
            ok, payload = self._request(
                "POST",
                "/api/bills/orders",
                payload={
                    "biller": biller,
                    "account_number": account,
                    "amount": amount,
                    "reference": reference or None,
                },
                extra_headers={"Idempotency-Key": self._order_request_key},
            )
        finally:
            self.submitting = False

        if ok and isinstance(payload, dict):
            tx_id = payload.get("id")
            reference_text = f" Reference: BILL-{tx_id}." if tx_id else ""
            message = (
                "Your bill request was received and sent for manual processing. "
                "It is pending; your wallet amount is reserved until the order is completed or refunded."
                + reference_text
            )
            self._order_request_key = uuid.uuid4().hex
            self._set_feedback(message, "success")
            self._show_popup("Request submitted", message)
            for field in ("biller_input", "account_input", "amount_input", "reference_input"):
                widget = self.ids.get(field)
                if widget is not None:
                    widget.text = ""
            return

        detail = self._extract_detail(payload) or "We couldn't submit the bill request. Please try again."
        self._set_feedback(detail, "error")
        self._show_popup("Bill request failed", detail)


Builder.load_string(KV)
