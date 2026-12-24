from kivy.lang import Builder
from kivy.properties import StringProperty
from decimal import Decimal, InvalidOperation
import uuid

from core.screen_actions import ActionScreen

KV = """
#:import dp kivy.metrics.dp
#:import sp kivy.metrics.sp
#:set BG (0.03, 0.04, 0.06, 1)
#:set SURFACE (0.08, 0.10, 0.14, 0.95)
#:set SURFACE_SOFT (0.12, 0.14, 0.18, 0.95)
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
                    text: "Settle utilities and invoices securely."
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

                        MDLabel:
                            text: "Account or meter number"
                            theme_text_color: "Custom"
                            text_color: TEXT_MAIN
                            font_size: sp(13 * root.text_scale)

                        MDTextField:
                            id: account_input
                            hint_text: "Account or meter number"
                            mode: "rectangle"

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

                        MDLabel:
                            text: "Reference (optional)"
                            theme_text_color: "Custom"
                            text_color: TEXT_MAIN
                            font_size: sp(13 * root.text_scale)

                        MDTextField:
                            id: reference_input
                            hint_text: "Reference or note"
                            mode: "rectangle"

                        MDFillRoundFlatIconButton:
                            text: "Submit Bill Payment"
                            icon: "file-send-outline"
                            md_bg_color: GOLD_SOFT
                            text_color: BG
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
    bill_hint = StringProperty("Bill payments are verified before final confirmation.")

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._bill_order_in_flight = False
        self._bill_order_key = ""
        self._bill_order_fingerprint = None

    def submit_bill_payment(self) -> None:
        biller = str(self.ids.get("biller_input").text if self.ids.get("biller_input") else "").strip()
        account = str(self.ids.get("account_input").text if self.ids.get("account_input") else "").strip()
        raw_amount = str(self.ids.get("amount_input").text if self.ids.get("amount_input") else "").strip()

        try:
            amount = Decimal(raw_amount.replace(",", "")) if raw_amount else Decimal("0")
            if not amount.is_finite() or amount.as_tuple().exponent < -2:
                raise InvalidOperation
            amount = amount.quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            amount = Decimal("0")

        if not biller or not account:
            self._set_feedback("Enter the biller name and account number to continue.", "error")
            return
        if len(biller) > 80 or len(account) > 80:
            self._set_feedback("Biller and account details must be 80 characters or fewer.", "error")
            return
        if amount <= 0:
            self._set_feedback("Enter a valid amount to continue.", "error")
            return
        if self._bill_order_in_flight:
            self._set_feedback("Your bill request is still processing. Please wait for its result.", "warning")
            return

        reference_widget = self.ids.get("reference_input")
        reference = str(reference_widget.text if reference_widget else "").strip()
        if len(reference) > 120:
            self._set_feedback("The reference must be 120 characters or fewer.", "error")
            return

        fingerprint = (biller, account, format(amount, ".2f"), reference)
        if fingerprint != self._bill_order_fingerprint or not self._bill_order_key:
            self._bill_order_key = uuid.uuid4().hex
            self._bill_order_fingerprint = fingerprint

        payload = {
            "biller": biller,
            "account_number": account,
            "amount": format(amount, ".2f"),
            "reference": reference or None,
        }
        self._bill_order_in_flight = True
        self._set_feedback("Submitting your bill request securely...", "info")
        self._request_async(
            "POST",
            "/api/bills/orders",
            payload=payload,
            callback=self._finish_bill_order,
            extra_headers={"Idempotency-Key": self._bill_order_key},
            timeout=(4, 18),
        )

    def _finish_bill_order(self, ok: bool, response: object) -> None:
        self._bill_order_in_flight = False
        if not ok:
            message = self._extract_detail(response)
            if isinstance(response, dict) and response.get("_auth_required"):
                self._show_auth_required(message)
                return
            self._set_feedback(message, "error")
            return

        order_id = response.get("id") if isinstance(response, dict) else None
        reference = f"BILL-{order_id}" if order_id is not None else ""
        amount = response.get("amount") if isinstance(response, dict) else None
        currency = response.get("currency", "GHS") if isinstance(response, dict) else "GHS"
        if isinstance(response, dict) and str(response.get("status", "")).lower() != "pending":
            self._set_feedback("The bill request was received. Check its status before taking further action.", "warning")
            return

        self._bill_order_key = ""
        self._bill_order_fingerprint = None
        message = "Your bill request is queued for manual completion. The amount has been reserved from your wallet."
        if amount is not None:
            try:
                formatted_amount = format(Decimal(str(amount)).quantize(Decimal("0.01")), ".2f")
            except (InvalidOperation, ValueError):
                formatted_amount = ""
            if formatted_amount:
                message += f"\nAmount: {currency} {formatted_amount}"
        if reference:
            message += f"\nReference: {reference}"
        message += "\nAn email with these details is queued for our operations team. We will update the order when it is completed."
        self._set_feedback(message, "success")


Builder.load_string(KV)

