import uuid
from threading import Thread

from kivy.clock import Clock
from kivy.lang import Builder
from kivy.properties import NumericProperty, StringProperty

from core.screen_actions import ActionScreen
from features.airtime_data.request_guard import RequestGuardMixin
from utils.network import detect_network, normalize_ghana_number

DEFAULT_PAYOUT_RATE = 0.8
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
<AirtimeCashScreen>:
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
                        text: "Airtime 2 Cash"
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
                            text: "Your phone number"
                            theme_text_color: "Custom"
                            text_color: TEXT_MAIN
                            font_size: sp(13 * root.text_scale)

                        MDTextField:
                            id: phone_input
                            hint_text: "Phone number, e.g. 0241234567"
                            mode: "rectangle"
                            disabled: root.loading
                            on_text: root.on_phone_change(self.text)

                        MDLabel:
                            text: root.network_helper_text
                            theme_text_color: "Custom"
                            text_color: TEXT_SUB
                            font_size: sp(11 * root.text_scale)
                            adaptive_height: True

                        MDLabel:
                            text: "Select network"
                            theme_text_color: "Custom"
                            text_color: TEXT_MAIN
                            font_size: sp(13 * root.text_scale)

                        MDGridLayout:
                            cols: 1 if root.compact_mode else 3
                            adaptive_height: True
                            row_default_height: dp(48 * root.layout_scale)
                            row_force_default: True
                            spacing: dp(10 * root.layout_scale)

                            MDCard:
                                radius: [dp(14 * root.layout_scale)]
                                md_bg_color: GOLD_SOFT if root.is_network_selected("MTN") else SURFACE_SOFT
                                disabled: root.loading
                                line_color: [0.56, 0.78, 0.68, 0.45] if root.is_network_selected("MTN") else [0.24, 0.28, 0.32, 0.5]
                                elevation: 0
                                padding: [dp(10 * root.layout_scale), 0, dp(10 * root.layout_scale), 0]
                                on_release: root.select_network("MTN")

                                MDLabel:
                                    text: "MTN"
                                    halign: "center"
                                    valign: "center"
                                    theme_text_color: "Custom"
                                    text_color: BG if root.is_network_selected("MTN") else TEXT_MAIN
                                    font_size: sp(13 * root.text_scale)
                                    bold: True

                            MDCard:
                                radius: [dp(14 * root.layout_scale)]
                                md_bg_color: GOLD_SOFT if root.is_network_selected("TELECEL") else SURFACE_SOFT
                                disabled: root.loading
                                line_color: [0.62, 0.52, 0.30, 0.45] if root.is_network_selected("TELECEL") else [0.24, 0.28, 0.32, 0.5]
                                elevation: 0
                                padding: [dp(10 * root.layout_scale), 0, dp(10 * root.layout_scale), 0]
                                on_release: root.select_network("TELECEL")

                                MDLabel:
                                    text: "Telecel"
                                    halign: "center"
                                    valign: "center"
                                    theme_text_color: "Custom"
                                    text_color: BG if root.is_network_selected("TELECEL") else TEXT_MAIN
                                    font_size: sp(13 * root.text_scale)
                                    bold: True

                            MDCard:
                                radius: [dp(14 * root.layout_scale)]
                                md_bg_color: SURFACE
                                line_color: [0.24, 0.28, 0.32, 0.35]
                                elevation: 0
                                padding: [dp(10 * root.layout_scale), 0, dp(10 * root.layout_scale), 0]

                                MDLabel:
                                    text: "AirtelTigo paused"
                                    halign: "center"
                                    valign: "center"
                                    theme_text_color: "Custom"
                                    text_color: TEXT_SUB
                                    font_size: sp(11 * root.text_scale)

                        MDLabel:
                            text: "Airtime amount"
                            theme_text_color: "Custom"
                            text_color: TEXT_MAIN
                            font_size: sp(13 * root.text_scale)

                        MDTextField:
                            id: amount_input
                            hint_text: "Amount in GHS"
                            mode: "rectangle"
                            input_filter: "float"
                            disabled: root.loading
                            on_text: root.on_amount_change(self.text)

                        MDCard:
                            radius: [dp(16 * root.layout_scale)]
                            md_bg_color: SURFACE_SOFT
                            elevation: 0
                            padding: [dp(12 * root.layout_scale)] * 4
                            adaptive_height: True

                            MDBoxLayout:
                                orientation: "vertical"
                                spacing: dp(4 * root.layout_scale)
                                adaptive_height: True

                                MDLabel:
                                    text: "Estimated cash payout"
                                    theme_text_color: "Custom"
                                    text_color: TEXT_SUB
                                    font_size: sp(11 * root.text_scale)
                                    adaptive_height: True

                                MDLabel:
                                    text: root.payout_estimate
                                    theme_text_color: "Custom"
                                    text_color: GOLD
                                    font_size: sp(17 * root.text_scale)
                                    bold: True
                                    halign: "center"
                                    size_hint_y: None
                                    adaptive_height: True
                                    text_size: self.width, None

                                MDLabel:
                                    text: "Platform fee: " + root.fee_estimate
                                    theme_text_color: "Custom"
                                    text_color: TEXT_SUB
                                    font_size: sp(10.5 * root.text_scale)
                                    adaptive_height: True

                        MDGridLayout:
                            cols: 1 if root.compact_mode else 2
                            adaptive_height: True
                            row_default_height: dp(52 * root.layout_scale)
                            row_force_default: True
                            spacing: dp(10 * root.layout_scale)

                            MDFillRoundFlatIconButton:
                                text: "Generate Number"
                                icon: "phone-forward"
                                md_bg_color: GOLD_SOFT
                                text_color: BG
                                disabled: root.loading
                                on_release: root.generate_merchant_number()

                            MDFillRoundFlatIconButton:
                                text: "Airtime Sent"
                                icon: "check-circle-outline"
                                md_bg_color: SURFACE_SOFT
                                text_color: TEXT_MAIN
                                disabled: root.loading
                                on_release: root.confirm_transfer()

                MDCard:
                    radius: [dp(20 * root.layout_scale)]
                    md_bg_color: SURFACE_SOFT
                    elevation: 0
                    padding: [dp(14 * root.layout_scale)] * 4
                    adaptive_height: True

                    MDBoxLayout:
                        orientation: "vertical"
                        spacing: dp(6 * root.layout_scale)
                        adaptive_height: True

                        MDLabel:
                            text: "Send airtime to this number"
                            theme_text_color: "Custom"
                            text_color: TEXT_SUB
                            font_size: sp(11 * root.text_scale)
                            adaptive_height: True

                        MDLabel:
                            text: "Merchant number"
                            theme_text_color: "Custom"
                            text_color: TEXT_SUB
                            font_size: sp(11 * root.text_scale)
                            adaptive_height: True

                        MDLabel:
                            text: root.merchant_number
                            theme_text_color: "Custom"
                            text_color: GOLD
                            font_size: sp(16 * root.text_scale)
                            bold: True
                            adaptive_height: True

                        MDLabel:
                            text: "Status"
                            theme_text_color: "Custom"
                            text_color: TEXT_SUB
                            font_size: sp(11 * root.text_scale)
                            adaptive_height: True

                        MDLabel:
                            text: root.sale_status_display
                            theme_text_color: "Custom"
                            text_color: TEXT_MAIN
                            font_size: sp(12.5 * root.text_scale)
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


class AirtimeCashScreen(RequestGuardMixin, ActionScreen):
    selected_network = StringProperty("")
    network_helper_text = StringProperty("We will auto-detect the network from the phone number.")
    payout_rate = NumericProperty(DEFAULT_PAYOUT_RATE)
    payout_estimate = StringProperty("GHS 0.00")
    fee_estimate = StringProperty("GHS 0.00")
    merchant_number = StringProperty("Generate a number to begin.")
    sale_id = StringProperty("")
    sale_status = StringProperty("")
    sale_status_display = StringProperty("Not submitted")

    def __init__(self, **kwargs):
        self._active_quote_details = None
        self._quote_idempotency_details = None
        self._quote_idempotency_key = ""
        super().__init__(**kwargs)

    def _set_loading(self, value: bool) -> None:
        self.loading = bool(value)

    def _set_selected_network(self, network: str, helper_text: str | None = None) -> None:
        self.selected_network = str(network or "").strip().upper()
        if helper_text is not None:
            self.network_helper_text = helper_text
        elif self.selected_network:
            self.network_helper_text = f"{self.selected_network} selected."
        else:
            self.network_helper_text = "We will auto-detect the network from the phone number."
    def _reset_submission_state(self) -> None:
        self.sale_id = ""
        self._active_quote_details = None
        self._quote_idempotency_details = None
        self._quote_idempotency_key = ""
        self._set_sale_status(None)
        self.merchant_number = "Generate a number to begin."
        self._set_feedback("", "info")

    def on_pre_enter(self, *_args):
        parent_on_pre_enter = getattr(super(), "on_pre_enter", None)
        if callable(parent_on_pre_enter):
            parent_on_pre_enter(*_args)

        phone_field = self.ids.get("phone_input")
        phone_value = str(phone_field.text if phone_field is not None else "").strip()
        if phone_value:
            self.on_phone_change(phone_value)
        else:
            self._set_selected_network("", "We will auto-detect the network from the phone number.")
        amount_field = self.ids.get("amount_input")
        self._update_estimate(amount_field.text if amount_field is not None else "")

    def on_leave(self, *_args):
        parent_on_leave = getattr(super(), "on_leave", None)
        if callable(parent_on_leave):
            parent_on_leave(*_args)
        self._reset_submission_state()

    def on_kv_post(self, _base_widget):
        super().on_kv_post(_base_widget)
        self._update_estimate()

    def _parse_amount(self, raw: str | None = None) -> float:
        if raw is None:
            raw = self.ids.get("amount_input").text if self.ids.get("amount_input") else ""
        try:
            value = float(str(raw or "").replace(",", "").strip())
        except ValueError:
            return 0.0
        return value if value > 0 else 0.0

    def _update_estimate(self, raw: str | None = None) -> None:
        amount = self._parse_amount(raw)
        payout = amount * float(self.payout_rate or DEFAULT_PAYOUT_RATE)
        fee = max(amount - payout, 0.0)
        self.payout_estimate = f"GHS {payout:,.2f}"
        self.fee_estimate = f"GHS {fee:,.2f}"

    def _current_quote_details(self):
        phone_field = self.ids.get("phone_input")
        phone = normalize_ghana_number(phone_field.text if phone_field is not None else "")
        amount = self._parse_amount()
        network = str(self.selected_network or detect_network(phone) or "").strip().upper()
        if (
            len(phone) != 10
            or not phone.isdigit()
            or amount <= 0
            or network not in {"MTN", "TELECEL"}
        ):
            return None
        return phone, network, round(amount, 2)

    def _invalidate_quote_if_form_changed(self) -> None:
        active_details = getattr(self, "_active_quote_details", None)
        if active_details and active_details != self._current_quote_details():
            self.sale_id = ""
            self._active_quote_details = None
            self.merchant_number = "Generate a number to begin."
            self._set_sale_status(None)
            self._set_feedback("Your details changed. Generate a new merchant number.", "info")

    def _set_sale_status(self, status: str | None) -> None:
        self.sale_status = str(status or "").strip()
        allowed = {
            "pending", "manual_review", "submitted", "processing", "verified",
            "payout_pending", "paid", "failed", "cancelled",
        }
        if self.sale_status.lower() in allowed:
            self.sale_status_display = self.sale_status.replace("_", " ").title()
        elif self.sale_status:
            self.sale_status = "pending"
            self.sale_status_display = "Pending"
        else:
            self.sale_status_display = "Not submitted"

    def on_amount_change(self, value: str) -> None:
        self._update_estimate(value)
        self._invalidate_quote_if_form_changed()

    def on_phone_change(self, value: str) -> None:
        normalized = normalize_ghana_number(value)
        detected = detect_network(normalized)
        if detected == "AIRTELTIGO":
            self._set_selected_network("", "AirtelTigo is temporarily paused. Choose MTN or Telecel.")
            self._invalidate_quote_if_form_changed()
            return
        if detected and detected != "UNKNOWN":
            self._set_selected_network(detected, f"Detected {detected} from {normalized}.")
        else:
            self._set_selected_network("", "Enter a valid Ghana number to auto-detect the network.")
        self._invalidate_quote_if_form_changed()

    def is_network_selected(self, network: str) -> bool:
        return self.selected_network == network

    def select_network(self, network: str) -> None:
        if str(network or "").strip().upper() == "AIRTELTIGO":
            self._set_feedback("AirtelTigo is temporarily paused. Please choose MTN or Telecel.", "warning")
            return
        self._set_selected_network(network)
        self._invalidate_quote_if_form_changed()

    def generate_merchant_number(self) -> None:
        if self.loading:
            return
        phone = normalize_ghana_number(self.ids.get("phone_input").text if self.ids.get("phone_input") else "")
        amount = self._parse_amount()
        network = self.selected_network or detect_network(phone)

        if not phone or len(phone) != 10 or not phone.isdigit():
            self._set_feedback("Enter a valid 10-digit phone number to continue.", "error")
            return
        if not amount:
            self._set_feedback("Enter the airtime amount you want to sell.", "error")
            return
        if not network or network == "UNKNOWN":
            self._set_feedback("Select a valid network to continue.", "error")
            return
        if network == "AIRTELTIGO":
            self._set_feedback("AirtelTigo is temporarily paused. Please choose MTN or Telecel.", "warning")
            return

        self._set_selected_network(network)
        self._update_estimate(str(amount))
        quote_details = (phone, network, round(amount, 2))
        if (
            getattr(self, "sale_id", "")
            and quote_details == getattr(self, "_active_quote_details", None)
            and getattr(self, "merchant_number", "")
        ):
            self._set_feedback("Your current merchant number is still ready to use.", "info")
            self._show_popup(
                "Merchant number ready",
                f"Send GHS {amount:,.2f} airtime to {self.merchant_number}.\n"
                f"Estimated MoMo payout: {self.payout_estimate}. Our team will verify and complete payout manually.",
            )
            return
        if quote_details != getattr(self, "_quote_idempotency_details", None) or not getattr(self, "_quote_idempotency_key", ""):
            self._quote_idempotency_details = quote_details
            self._quote_idempotency_key = str(uuid.uuid4())
        self._start_request(
            "Requesting merchant number...",
            self._generate_merchant_number_worker,
            phone,
            network,
            amount,
            self._quote_idempotency_key,
        )

    def confirm_transfer(self) -> None:
        if self.loading:
            return
        if not self.sale_id:
            self._set_feedback("Generate a merchant number first.", "warning")
            return
        if getattr(self, "_active_quote_details", None) != self._current_quote_details():
            self._invalidate_quote_if_form_changed()
            self._set_feedback("Your details changed. Generate a new merchant number before confirming.", "warning")
            return

        self._start_request(
            "Submitting transfer confirmation...",
            self._confirm_transfer_worker,
            self.sale_id,
        )

    def _start_request(self, message: str, worker, *args) -> None:
        self._set_feedback(message, "info")
        request_id = self._next_request_generation()
        self._set_loading(True)
        try:
            Thread(target=worker, args=(request_id, *args), daemon=True).start()
        except Exception:
            self._set_loading(False)
            self._set_feedback("Couldn't start the request. Please try again.", "error")

    def _generate_merchant_number_worker(self, request_id, phone, network, amount, idempotency_key="") -> None:
        try:
            request_options = {
                "payload": {"phone": phone, "network": network, "amount": amount, "currency": "GHS"},
                "failover": False,
            }
            if idempotency_key:
                request_options["extra_headers"] = {"Idempotency-Key": idempotency_key}
            ok, payload = self._request(
                "POST",
                "/api/airtime/cash/quote",
                **request_options,
            )
        except Exception as exc:
            Clock.schedule_once(
                lambda _dt, msg=str(exc), req=request_id: self._finish_request(req, msg or "Unable to generate a merchant number.")
            )
            return

        Clock.schedule_once(
            lambda _dt, req=request_id, res_ok=ok, res_payload=payload, sale_amount=amount, sale_phone=phone, sale_network=network: self._apply_merchant_number_result(
                req,
                res_ok,
                res_payload,
                sale_amount,
                sale_phone,
                sale_network,
            )
        )

    def _confirm_transfer_worker(self, request_id, sale_id) -> None:
        try:
            ok, payload = self._request(
                "POST",
                "/api/airtime/cash/confirm",
                payload={"sale_id": sale_id},
                failover=False,
            )
        except Exception as exc:
            Clock.schedule_once(
                lambda _dt, msg=str(exc), req=request_id: self._finish_request(req, msg or "Unable to confirm the transfer.")
            )
            return

        Clock.schedule_once(lambda _dt, req=request_id, res_ok=ok, res_payload=payload: self._apply_confirm_result(req, res_ok, res_payload))

    def _finish_request(self, request_id: int, message: str) -> None:
        if not self._is_current_request(request_id):
            return
        self._set_loading(False)
        safe_message = self._extract_detail({"detail": message})
        self._set_feedback(safe_message or "Couldn't complete that request. Check your connection and try again.", "error")

    def _apply_merchant_number_result(self, request_id, ok, payload, amount, phone, network) -> None:
        if not self._is_current_request(request_id):
            return
        try:
            if ok and isinstance(payload, dict):
                requested_details = (str(phone), str(network).strip().upper(), round(float(amount), 2))
                if requested_details != self._current_quote_details():
                    self._set_feedback(
                        "Your details changed while the number was being generated. Please generate a new number.",
                        "warning",
                    )
                    return
                sale_id = str(payload.get("sale_id") or "").strip()
                merchant_number = str(payload.get("merchant_number") or "").strip()
                if not sale_id or not merchant_number:
                    self.sale_id = ""
                    self._active_quote_details = None
                    self.merchant_number = "Generate a number to begin."
                    self._set_feedback("The service returned an incomplete quote. Please try again.", "error")
                    return
                self.sale_id = sale_id
                self._active_quote_details = (str(phone), str(network), round(float(amount), 2))
                self._set_sale_status(payload.get("status"))
                self.merchant_number = merchant_number
                payout_rate = payload.get("payout_rate")
                if payout_rate is not None:
                    try:
                        self.payout_rate = float(payout_rate)
                    except Exception:
                        pass
                self._update_estimate(str(amount))
                self._set_feedback("Merchant number generated.", "success")
                message = (
                    f"Send GHS {amount:,.2f} airtime to {self.merchant_number}.\n"
                    f"Estimated MoMo payout: {self.payout_estimate}. Our team will verify and complete payout manually."
                )
                self._show_popup("Merchant number ready", message)
                return

            detail = self._extract_detail(payload) or "Unable to generate a merchant number."
            self._set_feedback(detail, "error")
        finally:
            self._set_loading(False)

    def _apply_confirm_result(self, request_id, ok, payload) -> None:
        if not self._is_current_request(request_id):
            return
        try:
            if ok and isinstance(payload, dict):
                self._set_sale_status(payload.get("status"))
                status_text = self.sale_status_display or "Submitted"
                message = f"Airtime submitted. Status: {status_text}. We will verify it before payout."
                self._set_feedback("Airtime submitted for verification.", "success")
                self._show_popup("Airtime sent", message)
                return

            detail = self._extract_detail(payload) or "Unable to confirm the transfer."
            self._set_feedback(detail, "error")
        finally:
            self._set_loading(False)


Builder.load_string(KV)
