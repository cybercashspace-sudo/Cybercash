from __future__ import annotations

import threading
import uuid

from kivy.clock import Clock
from kivy.lang import Builder
from kivy.properties import BooleanProperty, DictProperty, StringProperty
from kivymd.app import MDApp

from api.client import api_client
from core.popup_manager import show_message_dialog
from core.responsive_screen import ResponsiveScreen
from utils.network import normalize_ghana_number


Builder.load_string(r"""
#:import dp kivy.metrics.dp
<AgentAfaRegistrationScreen>:
    MDBoxLayout:
        orientation: "vertical"
        md_bg_color: app.ui_background
        MDBoxLayout:
            size_hint_y: None
            height: dp(58)
            padding: [dp(12), dp(4), dp(16), dp(4)]
            spacing: dp(10)
            MDIconButton:
                icon: "arrow-left"
                theme_text_color: "Custom"
                text_color: app.gold
                on_release: root.go_back()
            MDLabel:
                text: "MTN AFA Registration"
                font_style: "Title"
                bold: True
                theme_text_color: "Custom"
                text_color: app.gold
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
                padding: [dp(18), dp(8), dp(18), dp(22)]
                spacing: dp(11)
                MDCard:
                    size_hint_y: None
                    adaptive_height: True
                    radius: [dp(16)]
                    md_bg_color: app.ui_surface
                    elevation: 0
                    padding: dp(14)
                    MDLabel:
                        text: root.status_text
                        theme_text_color: "Custom"
                        text_color: app.ui_text_primary
                        adaptive_height: True
                        text_size: self.width, None
                MDLabel:
                    text: "Member details"
                    theme_text_color: "Custom"
                    text_color: app.gold
                    bold: True
                    adaptive_height: True
                MDTextField:
                    id: full_name
                    hint_text: "Full name"
                    mode: "rectangle"
                    multiline: False
                    disabled: root.loading
                MDTextField:
                    id: phone_number
                    hint_text: "Phone number"
                    helper_text: "Enter a 10-digit Ghana number"
                    helper_text_mode: "on_focus"
                    mode: "rectangle"
                    multiline: False
                    input_filter: "int"
                    disabled: root.loading
                MDTextField:
                    id: town
                    hint_text: "Town or city"
                    mode: "rectangle"
                    multiline: False
                    disabled: root.loading
                MDTextField:
                    id: occupation
                    hint_text: "Occupation"
                    mode: "rectangle"
                    multiline: False
                    disabled: root.loading
                MDTextField:
                    id: id_type
                    hint_text: "ID type"
                    text: "Ghana Card"
                    mode: "rectangle"
                    multiline: False
                    disabled: root.loading
                MDTextField:
                    id: idnumber
                    hint_text: "Ghana Card ID number"
                    mode: "rectangle"
                    multiline: False
                    disabled: root.loading
                MDLabel:
                    text: "Review the details before submitting. The provider fee is confirmed when the order is accepted."
                    theme_text_color: "Hint"
                    font_size: "11sp"
                    adaptive_height: True
                    text_size: self.width, None
                MDRaisedButton:
                    text: "Submitting..." if root.loading else "Submit AFA registration"
                    size_hint_y: None
                    height: dp(52)
                    disabled: root.loading or root.request_uncertain
                    on_release: root.submit_registration()
        BottomNavBar:
            nav_variant: "agent"
            active_target: "agent"
            layout_scale: 1
            text_scale: 1
            icon_scale: 1
            bar_color: app.ui_surface
            active_color: app.gold
            inactive_color: app.ui_text_secondary

<AgentResultsCheckerScreen>:
    MDBoxLayout:
        orientation: "vertical"
        md_bg_color: app.ui_background
        MDBoxLayout:
            size_hint_y: None
            height: dp(58)
            padding: [dp(12), dp(4), dp(16), dp(4)]
            spacing: dp(10)
            MDIconButton:
                icon: "arrow-left"
                theme_text_color: "Custom"
                text_color: app.gold
                on_release: root.go_back()
            MDLabel:
                text: "Results Checker"
                font_style: "Title"
                bold: True
                theme_text_color: "Custom"
                text_color: app.gold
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
                padding: [dp(18), dp(8), dp(18), dp(22)]
                spacing: dp(11)
                MDCard:
                    size_hint_y: None
                    adaptive_height: True
                    radius: [dp(16)]
                    md_bg_color: app.ui_surface
                    elevation: 0
                    padding: dp(14)
                    MDLabel:
                        text: root.status_text
                        theme_text_color: "Custom"
                        text_color: app.ui_text_primary
                        adaptive_height: True
                        text_size: self.width, None
                MDLabel:
                    text: "Choose an exam"
                    theme_text_color: "Custom"
                    text_color: app.gold
                    bold: True
                    adaptive_height: True
                MDBoxLayout:
                    size_hint_y: None
                    height: dp(48)
                    spacing: dp(10)
                    MDRaisedButton:
                        id: exam_bece
                        text: "BECE"
                        disabled: root.loading or root.pending_order
                        on_release: root.select_exam("bece")
                    MDRaisedButton:
                        id: exam_wassce
                        text: "WASSCE"
                        disabled: root.loading or root.pending_order
                        on_release: root.select_exam("wassce")
                MDLabel:
                    text: root.info_text
                    theme_text_color: "Secondary"
                    font_size: "12sp"
                    adaptive_height: True
                    text_size: self.width, None
                MDTextField:
                    id: checker_phone
                    hint_text: "Phone number (optional)"
                    mode: "rectangle"
                    multiline: False
                    input_filter: "int"
                    disabled: root.pending_order or root.submitting
                MDLabel:
                    text: "Retrieve a previous purchase"
                    theme_text_color: "Custom"
                    text_color: app.gold
                    bold: True
                    adaptive_height: True
                MDTextField:
                    id: order_id
                    hint_text: "Checker order number"
                    mode: "rectangle"
                    multiline: False
                    input_filter: "int"
                    disabled: root.submitting
                MDRaisedButton:
                    text: "Retrieve my checker"
                    size_hint_y: None
                    height: dp(46)
                    disabled: root.submitting or not root.ids.order_id.text.strip()
                    on_release: root.retrieve_checker()
                MDRaisedButton:
                    text: "Please wait..." if root.submitting else ("Retry purchase" if root.pending_order else "Buy results checker")
                    size_hint_y: None
                    height: dp(52)
                    disabled: root.loading or root.submitting or not root.can_purchase
                    on_release: root.purchase_checker()
        BottomNavBar:
            nav_variant: "agent"
            active_target: "agent"
            layout_scale: 1
            text_scale: 1
            icon_scale: 1
            bar_color: app.ui_surface
            active_color: app.gold
            inactive_color: app.ui_text_secondary

<AgentCashWithdrawalScreen>:
    MDBoxLayout:
        orientation: "vertical"
        md_bg_color: app.ui_background
        MDBoxLayout:
            size_hint_y: None
            height: dp(58)
            padding: [dp(12), dp(4), dp(16), dp(4)]
            spacing: dp(10)
            MDIconButton:
                icon: "arrow-left"
                theme_text_color: "Custom"
                text_color: app.gold
                on_release: root.go_back()
            MDLabel:
                text: "Cash Withdrawal"
                font_style: "Title"
                bold: True
                theme_text_color: "Custom"
                text_color: app.gold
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
                padding: [dp(18), dp(8), dp(18), dp(22)]
                spacing: dp(11)
                MDCard:
                    size_hint_y: None
                    adaptive_height: True
                    radius: [dp(16)]
                    md_bg_color: app.ui_surface
                    elevation: 0
                    padding: dp(14)
                    MDLabel:
                        text: root.status_text
                        theme_text_color: "Custom"
                        text_color: app.ui_text_primary
                        adaptive_height: True
                        text_size: self.width, None
                MDLabel:
                    text: "Customer payout"
                    theme_text_color: "Custom"
                    text_color: app.gold
                    bold: True
                    adaptive_height: True
                MDTextField:
                    id: withdraw_phone
                    hint_text: "Registered phone number"
                    helper_text: "Enter the number linked to the customer wallet"
                    helper_text_mode: "on_focus"
                    mode: "rectangle"
                    multiline: False
                    input_filter: "int"
                    disabled: root.submitting
                MDTextField:
                    id: withdraw_amount
                    hint_text: "Cash-out amount (GHS)"
                    helper_text: "A 5% fee is added to the wallet debit"
                    helper_text_mode: "on_focus"
                    mode: "rectangle"
                    multiline: False
                    input_filter: "float"
                    disabled: root.submitting
                    on_text: root.update_summary()
                MDCard:
                    size_hint_y: None
                    adaptive_height: True
                    radius: [dp(16)]
                    md_bg_color: app.ui_surface
                    elevation: 0
                    padding: dp(14)
                    MDBoxLayout:
                        orientation: "vertical"
                        adaptive_height: True
                        spacing: dp(5)
                        MDLabel:
                            text: "Estimated wallet debit"
                            theme_text_color: "Secondary"
                            adaptive_height: True
                        MDLabel:
                            text: root.debit_text
                            theme_text_color: "Custom"
                            text_color: app.gold
                            font_style: "Title"
                            bold: True
                            adaptive_height: True
                        MDLabel:
                            text: root.breakdown_text
                            theme_text_color: "Secondary"
                            font_size: "12sp"
                            adaptive_height: True
                            text_size: self.width, None
                MDLabel:
                    text: "The customer receives the cash-out amount. The wallet debit includes the withdrawal fee."
                    theme_text_color: "Secondary"
                    font_size: "12sp"
                    adaptive_height: True
                    text_size: self.width, None
                MDRaisedButton:
                    text: "Please wait..." if root.submitting else "Confirm withdrawal"
                    size_hint_y: None
                    height: dp(52)
                    disabled: root.submitting
                    on_release: root.submit_withdrawal()
        BottomNavBar:
            nav_variant: "agent"
            active_target: "agent"
            layout_scale: 1
            text_scale: 1
            icon_scale: 1
            bar_color: app.ui_surface
            active_color: app.gold
            inactive_color: app.ui_text_secondary


<AgentCashDepositScreen>:
    MDBoxLayout:
        orientation: "vertical"
        md_bg_color: app.ui_background
        MDBoxLayout:
            size_hint_y: None
            height: dp(58)
            padding: [dp(12), dp(4), dp(16), dp(4)]
            spacing: dp(10)
            MDIconButton:
                icon: "arrow-left"
                theme_text_color: "Custom"
                text_color: app.gold
                on_release: root.go_back()
            MDLabel:
                text: "Agent Deposit"
                font_style: "Title"
                bold: True
                theme_text_color: "Custom"
                text_color: app.gold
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
                padding: [dp(18), dp(8), dp(18), dp(22)]
                spacing: dp(11)
                MDCard:
                    size_hint_y: None
                    adaptive_height: True
                    radius: [dp(16)]
                    md_bg_color: app.ui_surface
                    elevation: 0
                    padding: dp(14)
                    MDLabel:
                        text: root.status_text
                        theme_text_color: "Custom"
                        text_color: app.ui_text_primary
                        adaptive_height: True
                        text_size: self.width, None
                MDLabel:
                    text: "Customer wallet"
                    theme_text_color: "Custom"
                    text_color: app.gold
                    bold: True
                    adaptive_height: True
                MDTextField:
                    id: deposit_phone
                    hint_text: "Registered phone number"
                    helper_text: "Use the number linked to the customer wallet"
                    helper_text_mode: "on_focus"
                    mode: "rectangle"
                    multiline: False
                    input_filter: "int"
                    disabled: root.submitting
                MDTextField:
                    id: deposit_amount
                    hint_text: "Deposit amount (GHS)"
                    helper_text: "A 5% fee is deducted from the amount"
                    helper_text_mode: "on_focus"
                    mode: "rectangle"
                    multiline: False
                    input_filter: "float"
                    disabled: root.submitting
                    on_text: root.update_summary()
                MDCard:
                    size_hint_y: None
                    adaptive_height: True
                    radius: [dp(16)]
                    md_bg_color: app.ui_surface
                    elevation: 0
                    padding: dp(14)
                    MDBoxLayout:
                        orientation: "vertical"
                        adaptive_height: True
                        spacing: dp(5)
                        MDLabel:
                            text: "Estimated customer credit"
                            theme_text_color: "Secondary"
                            adaptive_height: True
                        MDLabel:
                            text: root.net_text
                            theme_text_color: "Custom"
                            text_color: app.gold
                            font_style: "Title"
                            bold: True
                            adaptive_height: True
                        MDLabel:
                            text: root.breakdown_text
                            theme_text_color: "Secondary"
                            font_size: "12sp"
                            adaptive_height: True
                            text_size: self.width, None
                MDLabel:
                    text: "The customer receives the net credit after the fee. The backend confirms the final wallet update."
                    theme_text_color: "Secondary"
                    font_size: "12sp"
                    adaptive_height: True
                    text_size: self.width, None
                MDRaisedButton:
                    text: "Please wait..." if root.submitting else "Confirm deposit"
                    size_hint_y: None
                    height: dp(52)
                    disabled: root.submitting
                    on_release: root.submit_deposit()
        BottomNavBar:
            nav_variant: "agent"
            active_target: "agent"
            layout_scale: 1
            text_scale: 1
            icon_scale: 1
            bar_color: app.ui_surface
            active_color: app.gold
            inactive_color: app.ui_text_secondary

""")


class _AgentServiceScreen(ResponsiveScreen):
    def _owner(self):
        app = MDApp.get_running_app()
        manager = getattr(app, "root", None) if app else None
        try:
            if manager and manager.has_screen("agent"):
                return manager.get_screen("agent")
        except Exception:
            return None
        return None

    def _show(self, title, message):
        show_message_dialog(self, title=title, message=message, close_label="Close")

    def _token_ok(self):
        app = MDApp.get_running_app()
        return bool(str(getattr(app, "access_token", "") or "").strip())


class AgentAfaRegistrationScreen(_AgentServiceScreen):
    loading = BooleanProperty(False)
    request_uncertain = BooleanProperty(False)
    status_text = StringProperty("Complete the member details, then submit the registration.")

    def on_pre_enter(self, *_args):
        if "id_type" in self.ids and not self.ids.id_type.text:
            self.ids.id_type.text = "Ghana Card"
        notice = getattr(self, "_deferred_message", None)
        if notice:
            self._deferred_message = None
            self._show(*notice)
        owner = self._owner()
        self.request_uncertain = bool(getattr(owner, "_afa_request_uncertain", False))
        self.status_text = "A previous request needs confirmation. Check recent activity before retrying." if self.request_uncertain else "Complete the member details, then submit the registration."

    def submit_registration(self):
        if self.loading:
            return
        owner = self._owner()
        if getattr(owner, "_afa_registration_in_flight", False):
            return self._show("Registration in progress", "Please wait for the current AFA request to finish.")
        if self.request_uncertain or getattr(owner, "_afa_request_uncertain", False):
            return self._show("Check before retrying", "We couldn't confirm whether iData accepted the previous request. Check recent activity or contact support before trying again.")
        if not self._token_ok():
            return self._show("Sign in required", "Please sign in again before submitting this registration.")
        keys = ("full_name", "phone_number", "town", "occupation", "id_type", "idnumber")
        payload = {key: str(self.ids[key].text or "").strip() for key in keys}
        payload["client_reference"] = uuid.uuid4().hex
        if any(not payload[key] for key in keys):
            return self._show("Details required", "Complete all AFA registration fields before submitting.")
        phone = normalize_ghana_number(payload["phone_number"])
        if len(phone) != 10 or not phone.isdigit():
            return self._show("Check phone number", "Enter a valid 10-digit Ghana phone number.")
        payload["phone_number"] = phone
        self.loading = True
        self.status_text = "Submitting securely. Please wait."
        if owner:
            owner._afa_registration_in_flight = True
            owner._afa_request_uncertain = False
        for key in keys:
            self.ids[key].text = ""
        def worker():
            try:
                result = api_client.request("POST", "/agent-transactions/afa-registration", payload=payload, timeout=25)
            except Exception:
                result = {"ok": False, "status_code": 0, "data": {}}
            Clock.schedule_once(lambda _dt, response=result: self._apply(result=response, owner=owner))
        try:
            threading.Thread(target=worker, daemon=True).start()
        except Exception:
            self._apply({"ok": False, "status_code": 0, "data": {}}, owner)

    def _apply(self, result, owner):
        self.loading = False
        result = result if isinstance(result, dict) else {}
        code = int(result.get("status_code") or 0)
        uncertain = not result.get("ok") and (code == 0 or code >= 500)
        response_data = result.get("data") if isinstance(result.get("data"), dict) else {}
        if result.get("ok") and str(response_data.get("status") or "").lower() == "processing":
            self.request_uncertain = True
            self.status_text = "Registration is being confirmed. Check recent activity before retrying."
            if owner:
                owner._afa_request_uncertain = True
                owner._afa_registration_in_flight = False
            if self._is_screen_active():
                self._show("Registration being confirmed", "We are checking the provider response. Check recent activity or contact support before submitting again.")
            else:
                self._deferred_message = ("Registration being confirmed", "Check recent activity before submitting again.")
            return
        if owner:
            owner._afa_request_uncertain = uncertain
            owner._afa_registration_in_flight = uncertain
        self.request_uncertain = uncertain
        if result.get("ok"):
            data = result.get("data") if isinstance(result.get("data"), dict) else {}
            order = "".join(c for c in str(data.get("order_id") or "submitted") if c.isprintable())[:48]
            try:
                amount = float(data.get("amount") or 0)
            except (TypeError, ValueError):
                amount = 0
            msg = f"MTN AFA registration submitted. Order: {order}."
            if amount > 0:
                msg += f" Provider fee: GHS {amount:.2f}."
            self.status_text = "Registration submitted."
            if owner:
                owner._afa_registration_in_flight = False
                try:
                    owner.load_transactions()
                except Exception:
                    pass
            if self._is_screen_active():
                self._show("Registration submitted", msg)
            else:
                self._deferred_message = ("Registration submitted", msg)
            return
        if uncertain:
            msg = "We couldn't confirm whether iData accepted the request. Check recent activity or contact support before submitting again."
        else:
            msg = {400: "Check the registration details and try again.", 401: "Please sign in again.", 402: "Your wallet balance is too low for this registration.", 403: "This registration is unavailable for the account right now."}.get(code, "We couldn't submit the registration. Check your connection and try again.")
            if code == 424 and isinstance(response_data.get("detail"), str):
                msg = response_data["detail"][:240]
            if owner:
                owner._afa_registration_in_flight = False
        self.status_text = "We couldn't confirm the registration. Review recent activity before retrying." if uncertain else "Registration not submitted. Review the details and try again."
        if self._is_screen_active():
            self._show("Registration not confirmed", msg)
        else:
            self._deferred_message = ("Registration not confirmed", msg)

    def on_leave(self, *_args):
        for key in ("full_name", "phone_number", "town", "occupation", "id_type", "idnumber"):
            field = self.ids.get(key)
            if field:
                field.text = ""
        parent = getattr(super(), "on_leave", None)
        if callable(parent):
            return parent(*_args)


class AgentResultsCheckerScreen(_AgentServiceScreen):
    loading = BooleanProperty(False)
    submitting = BooleanProperty(False)
    pending_order = BooleanProperty(False)
    can_purchase = BooleanProperty(False)
    selected_exam = StringProperty("bece")
    info_text = StringProperty("Loading live price and stock...")
    status_text = StringProperty("Choose an exam to view its price and availability.")
    checker_info = DictProperty({})

    def __init__(self, **kwargs):
        self._pending = None
        self._info_busy = False
        super().__init__(**kwargs)

    def on_pre_enter(self, *_args):
        notice = getattr(self, "_deferred_message", None)
        if notice:
            self._deferred_message = None
            self._show(*notice)
        owner = self._owner()
        pending = getattr(owner, "_checker_pending_order", None) if owner else None
        self._pending = dict(pending) if isinstance(pending, dict) else None
        self.pending_order = bool(self._pending)
        self.selected_exam = str((self._pending or {}).get("exam") or "bece").lower()
        self.ids.checker_phone.text = str((self._pending or {}).get("phone") or "")
        self._style_exam_buttons()
        self.refresh_selection()
        if not self._info_busy:
            self.load_checker_info()

    def refresh_content_from_pull(self):
        return self.load_checker_info()

    def load_checker_info(self):
        if self._info_busy or self.submitting:
            return False
        if not self._token_ok():
            self.info_text = "Sign in again to load checker prices."
            return False
        self._info_busy = True
        self.loading = True
        def worker():
            try:
                response = api_client.request("GET", "/agent-transactions/checker-info", timeout=15)
            except Exception:
                response = {"ok": False, "status_code": 0, "data": {}}
            Clock.schedule_once(lambda _dt, result=response: self._apply_info(result))
        try:
            threading.Thread(target=worker, daemon=True).start()
            return True
        except Exception:
            self._info_busy = False
            self.loading = False
            self.info_text = "Live price unavailable. Pull down to try again."
            return False

    def _apply_info(self, response):
        self._info_busy = False
        self.loading = False
        safe = {}
        data = response.get("data") if isinstance(response, dict) and response.get("ok") else {}
        exams = data.get("exams") if isinstance(data, dict) else None
        for item in exams if isinstance(exams, list) else []:
            if not isinstance(item, dict):
                continue
            key = str(item.get("exam") or "").lower()
            if key not in {"bece", "wassce"}:
                continue
            try:
                price = max(float(item.get("price") or 0), 0)
            except (TypeError, ValueError):
                price = 0
            stock = item.get("in_stock") is True or str(item.get("in_stock") or "").lower() in {"1", "true", "yes", "available"}
            safe[key] = {"price": price, "in_stock": stock}
        self.checker_info = safe
        self.info_text = "Live price and stock updated." if safe else "We couldn't load prices. Pull down to retry."
        self.refresh_selection()

    def select_exam(self, exam):
        if self.pending_order or exam not in {"bece", "wassce"}:
            return
        self.selected_exam = exam
        self._style_exam_buttons()
        self.refresh_selection()

    def _style_exam_buttons(self):
        for exam in ("bece", "wassce"):
            button = self.ids.get("exam_" + exam)
            if button:
                button.md_bg_color = [0.31, 0.46, 0.36, 1] if exam == self.selected_exam else [0.16, 0.20, 0.19, 1]

    def refresh_selection(self, *_args):
        record = self.checker_info.get(self.selected_exam, {})
        if self.pending_order:
            self.status_text = "A previous request is pending. Retry uses its original reference to avoid a second charge."
            available = True
        elif record:
            try:
                price = float(record.get("price") or 0)
            except (TypeError, ValueError):
                price = 0
            available = bool(record.get("in_stock")) and price > 0
            self.status_text = f"{self.selected_exam.upper()} Â· GHS {price:.2f} Â· " + ("Available" if available else "Out of stock")
        else:
            available = False
            self.status_text = "Choose an exam to view its live price."
        raw = str(self.ids.checker_phone.text or "").strip()
        normalized = normalize_ghana_number(raw)
        phone_ok = not raw or (len(normalized) == 10 and normalized.isdigit())
        owner = self._owner()
        self.can_purchase = bool(available and phone_ok and not self.loading and not self.submitting and not getattr(owner, "_checker_request_in_flight", False))

    def purchase_checker(self):
        if self.loading or self.submitting:
            return
        owner = self._owner()
        if getattr(owner, "_checker_request_in_flight", False):
            return self._show("Purchase in progress", "Please wait for the current request to finish.")
        if not self._token_ok():
            return self._show("Sign in required", "Please sign in before purchasing a checker.")
        raw = str(self.ids.checker_phone.text or "").strip()
        phone = normalize_ghana_number(raw) if raw else ""
        if raw and (len(phone) != 10 or not phone.isdigit()):
            return self._show("Check phone number", "Enter a valid 10-digit Ghana number or leave it blank.")
        if self._pending:
            payload = dict(self._pending)
        else:
            record = self.checker_info.get(self.selected_exam, {})
            if not record.get("in_stock"):
                return self._show("Unavailable", "This exam is out of stock. Refresh and try later.")
            payload = {"exam": self.selected_exam, "client_reference": str(uuid.uuid4())}
            if phone:
                payload["phone"] = phone
            self._pending = dict(payload)
            if owner:
                owner._checker_pending_order = dict(payload)
            self.pending_order = True
        self.submitting = self.loading = True
        self.status_text = "Submitting securely. Please wait."
        if owner:
            owner._checker_request_in_flight = True
        def worker():
            try:
                result = api_client.request("POST", "/agent-transactions/checker-order", payload=payload, timeout=30)
            except Exception:
                result = {"ok": False, "status_code": 0, "data": {}}
            Clock.schedule_once(lambda _dt, response=result: self._apply_purchase(response, owner))
        try:
            threading.Thread(target=worker, daemon=True).start()
        except Exception:
            self._apply_purchase({"ok": False, "status_code": 0, "data": {}}, owner)

    def _receipt(self, data):
        exam = str(data.get("exam") or self.selected_exam).upper()
        if exam not in {"BECE", "WASSCE"}:
            exam = self.selected_exam.upper()
        pin = "".join(c for c in str(data.get("pin") or "") if c.isprintable())[:64]
        serial = "".join(c for c in str(data.get("serial") or "") if c.isprintable())[:64]
        order_id = "".join(c for c in str(data.get("order_id") or "") if c.isprintable())[:40]
        site = "https://eresults.waecgh.org/" if exam == "BECE" else "https://ghana.waecdirect.org/"
        lines = [f"{exam} results checker", f"PIN: {pin}" if pin else "", f"Serial: {serial}" if serial else "", f"Results website: {site}", f"Order: {order_id}" if order_id else ""]
        try:
            amount = float(data.get("amount") or 0)
        except (TypeError, ValueError):
            amount = 0
        if amount > 0:
            lines.append(f"Amount: GHS {amount:.2f}")
        if not pin and not serial:
            lines.append("Use Retrieve My Checker with the order number to load its credentials.")
        return "\n".join(line for line in lines if line)

    @staticmethod
    def _friendly_error(response):
        code = int(response.get("status_code") or 0) if isinstance(response, dict) else 0
        data = response.get("data") if isinstance(response, dict) else {}
        detail = str((data or {}).get("code") or (data or {}).get("error") or (data or {}).get("detail") or "").lower() if isinstance(data, dict) else ""
        if code == 400:
            return "Check the exam and phone details, then try again."
        if code == 401:
            return "Please sign in again to continue."
        if code == 402:
            return "Your wallet balance is too low for this checker."
        if code == 403:
            return "This checker service is unavailable for your account right now."
        if code == 409 and "stock" in detail:
            return "This exam is out of stock. Nothing was charged."
        if code == 409:
            return "The service is busy. Wait a few seconds and retry the same request."
        if code == 503:
            return "Results checker purchases are paused. Please try again later."
        if code == 424 and isinstance(data, dict) and isinstance(data.get("detail"), str):
            return data["detail"][:240]
        if code == 0 or code >= 500:
            return "We couldn't confirm the purchase yet. Retry safely with the same request reference."
        return "We couldn't complete this request. Please try again."

    def _apply_purchase(self, response, owner):
        self.submitting = self.loading = False
        if owner:
            owner._checker_request_in_flight = False
        if isinstance(response, dict) and response.get("ok") and isinstance(response.get("data"), dict):
            data = response["data"]
            if str(data.get("status") or "").lower() == "processing":
                self.pending_order = True
                self.status_text = "Purchase is still being confirmed. Retry with the saved reference or retrieve it when ready."
                order_id = str(data.get("order_id") or "").strip()
                if order_id.isdigit():
                    self.ids.order_id.text = order_id
                if self._is_screen_active():
                    self._show("Purchase processing", str(data.get("message") or "Your request is being confirmed. Retry safely with the same reference."))
                else:
                    self._deferred_message = ("Purchase processing", "Reopen Results Checker to retry or retrieve the order.")
                self.refresh_selection()
                return
            message = self._receipt(data)
            self._pending = None
            self.pending_order = False
            if owner:
                owner._checker_pending_order = None
                owner.status_text = "Results checker purchase completed."
            self.status_text = "Purchase complete. Keep the PIN and serial private."
            title = "Purchase complete"
        else:
            message = self._friendly_error(response)
            code = int((response or {}).get("status_code") or 0)
            data = (response or {}).get("data") or {}
            detail = str((data or {}).get("code") or (data or {}).get("error") or (data or {}).get("detail") or "").lower() if isinstance(data, dict) else ""
            if code in {400, 402, 403, 424} or (code == 409 and ("stock" in detail or "new request" in detail)):
                self._pending = None
                self.pending_order = False
                if owner:
                    owner._checker_pending_order = None
            self.status_text = "Request needs attention. Retry safely with the saved reference when available."
            title = "Purchase not confirmed"
        if self._is_screen_active():
            self._show(title, message)
        else:
            self._deferred_message = ("Purchase result", "The request finished while you were away. Reopen Results Checker and retrieve it using the order number.")
        self._style_exam_buttons()
        self.refresh_selection()

    def retrieve_checker(self):
        if self.submitting:
            return
        order = str(self.ids.order_id.text or "").strip()
        if not order.isdigit():
            return self._show("Order number required", "Enter the order number from your checker receipt.")
        if not self._token_ok():
            return self._show("Sign in required", "Please sign in again to retrieve your checker.")
        self.submitting = self.loading = True
        self.status_text = "Retrieving your checker..."
        def worker():
            try:
                result = api_client.request("GET", f"/agent-transactions/checker-order/{order}", timeout=20)
            except Exception:
                result = {"ok": False, "status_code": 0, "data": {}}
            Clock.schedule_once(lambda _dt, response=result: self._apply_retrieval(response))
        try:
            threading.Thread(target=worker, daemon=True).start()
        except Exception:
            self._apply_retrieval({"ok": False, "status_code": 0, "data": {}})

    def _apply_retrieval(self, response):
        self.submitting = self.loading = False
        if isinstance(response, dict) and response.get("ok") and isinstance(response.get("data"), dict):
            self.status_text = "Checker retrieved. Keep the PIN and serial private."
            if self._is_screen_active():
                self._show("Your checker", self._receipt(response["data"]))
            else:
                self._deferred_message = ("Checker retrieved", "Your checker request finished while you were away. Reopen this screen to retrieve the credentials again.")
        else:
            self.status_text = "We couldn't retrieve this checker. Check the order number and try again."
            self._show("Checker unavailable", self._friendly_error(response))

    def on_leave(self, *_args):
        self.ids.order_id.text = ""
        parent = getattr(super(), "on_leave", None)
        if callable(parent):
            return parent(*_args)


class AgentCashWithdrawalScreen(_AgentServiceScreen):
    submitting = BooleanProperty(False)
    status_text = StringProperty("Enter the registered customer number and cash-out amount.")
    debit_text = StringProperty("GHS 0.00")
    breakdown_text = StringProperty("Cash-out GHS 0.00  Â·  Fee GHS 0.00")

    def on_pre_enter(self, *_args):
        self.submitting = False
        self.status_text = "Enter the registered customer number and cash-out amount."
        self.update_summary()

    def pull_to_refresh(self):
        owner = self._owner()
        if owner:
            try:
                owner.load_transactions()
            except Exception:
                pass
        self.update_summary()
        return True

    def update_summary(self, *_args):
        try:
            amount = float(str(self.ids.withdraw_amount.text or "").replace(",", "").strip())
            if amount < 0:
                amount = 0
        except (TypeError, ValueError):
            amount = 0
        fee = round(amount * 0.05, 2)
        total = round(amount + fee, 2)
        self.debit_text = f"GHS {total:,.2f}"
        self.breakdown_text = f"Cash-out GHS {amount:,.2f}  Â·  Fee GHS {fee:,.2f}"

    def submit_withdrawal(self):
        if self.submitting:
            return
        owner = self._owner()
        if not self._token_ok():
            return self._show("Sign in required", "Please sign in before processing a cash withdrawal.")
        if owner and getattr(owner, "_cash_withdrawal_request_in_flight", False):
            return self._show("Withdrawal in progress", "Please wait for the current cash withdrawal to finish.")
        customer_phone = normalize_ghana_number(self.ids.withdraw_phone.text)
        if not customer_phone or len(customer_phone) != 10 or not customer_phone.isdigit():
            return self._show("Check phone number", "Enter the registered 10-digit Ghana phone number linked to the wallet.")
        try:
            amount = round(float(str(self.ids.withdraw_amount.text or "").replace(",", "").strip()), 2)
        except (TypeError, ValueError):
            amount = 0
        if amount <= 0:
            return self._show("Check amount", "Enter a valid cash-out amount greater than zero.")
        fee = round(amount * 0.05, 2)
        total_debit = round(amount + fee, 2)
        if owner is None or not callable(getattr(owner, "_post_agent_action", None)):
            return self._show("Service unavailable", "Cash withdrawal is unavailable right now. Please go back and try again.")
        self.submitting = True
        self.status_text = "Submitting withdrawal securely..."
        owner._cash_withdrawal_request_in_flight = True

        def completed(ok, _message):
            self.submitting = False
            owner._cash_withdrawal_request_in_flight = False
            self.status_text = "Withdrawal submitted successfully." if ok else "Withdrawal was not completed. Review the message and try again."

        owner._post_agent_action(
            "/agent-transactions/cash-withdrawal",
            payload={"customer_phone": customer_phone, "amount": amount, "currency": "GHS"},
            success_message=f"Cash withdrawal submitted successfully. Fee: GHS {fee:.2f}. Total debit: GHS {total_debit:.2f}.",
            timeout_seconds=20,
            on_complete=completed,
        )

    def on_leave(self, *_args):
        for key in ("withdraw_phone", "withdraw_amount"):
            field = self.ids.get(key)
            if field:
                field.text = ""
        parent = getattr(super(), "on_leave", None)
        if callable(parent):
            return parent(*_args)


class AgentCashDepositScreen(_AgentServiceScreen):
    submitting = BooleanProperty(False)
    status_text = StringProperty("Enter the registered customer number and deposit amount.")
    net_text = StringProperty("GHS 0.00")
    breakdown_text = StringProperty("Deposit GHS 0.00  Â·  Fee GHS 0.00")

    def on_pre_enter(self, *_args):
        self.submitting = False
        self.status_text = "Enter the registered customer number and deposit amount."
        self.update_summary()

    def pull_to_refresh(self):
        owner = self._owner()
        if owner:
            try:
                owner.load_transactions()
            except Exception:
                pass
        self.update_summary()
        return True

    def update_summary(self, *_args):
        try:
            amount = float(str(self.ids.deposit_amount.text or "").replace(",", "").strip())
            if amount < 0:
                amount = 0
        except (TypeError, ValueError):
            amount = 0
        fee = round(amount * 0.05, 2)
        net = round(amount - fee, 2)
        self.net_text = f"GHS {net:,.2f}"
        self.breakdown_text = f"Deposit GHS {amount:,.2f}  Â·  Fee GHS {fee:,.2f}"

    def submit_deposit(self):
        if self.submitting:
            return
        owner = self._owner()
        if not self._token_ok():
            return self._show("Sign in required", "Please sign in before funding a customer wallet.")
        if owner and getattr(owner, "_cash_deposit_request_in_flight", False):
            return self._show("Deposit in progress", "Please wait for the current wallet deposit to finish.")
        phone = normalize_ghana_number(self.ids.deposit_phone.text)
        if not phone or len(phone) != 10 or not phone.isdigit():
            return self._show("Check phone number", "Enter the registered 10-digit Ghana phone number linked to the wallet.")
        try:
            amount = round(float(str(self.ids.deposit_amount.text or "").replace(",", "").strip()), 2)
        except (TypeError, ValueError):
            amount = 0
        if amount <= 0:
            return self._show("Check amount", "Enter a valid deposit amount greater than zero.")
        fee = round(amount * 0.05, 2)
        net = round(amount - fee, 2)
        if net <= 0:
            return self._show("Check amount", "The deposit amount is too small after the fee.")
        if owner is None or not callable(getattr(owner, "_post_agent_action", None)):
            return self._show("Service unavailable", "Wallet deposits are unavailable right now. Please go back and try again.")

        payload = {
            "customer_phone": phone,
            "amount": amount,
            "currency": "GHS",
            "topup_fee_rate": 0.05,
        }
        # Reuse the same idempotency key only for a retry of the same request.
        request_signature = (phone, amount, "GHS")
        if getattr(owner, "_cash_deposit_request_signature", None) != request_signature:
            owner._cash_deposit_request_signature = request_signature
            owner._cash_deposit_request_key = uuid.uuid4().hex
        request_key = owner._cash_deposit_request_key
        self.submitting = True
        self.status_text = "Submitting deposit securely..."
        owner._cash_deposit_request_in_flight = True

        def completed(ok, _message):
            self.submitting = False
            owner._cash_deposit_request_in_flight = False
            if ok:
                owner._cash_deposit_request_signature = None
                owner._cash_deposit_request_key = None
            self.status_text = "Deposit completed successfully." if ok else "Deposit was not confirmed. Review the message before retrying."

        owner._post_agent_action(
            "/agent-transactions/cash-deposit",
            payload=payload,
            success_message=f"User funded successfully. Net credit: GHS {net:.2f}. Fee: GHS {fee:.2f}.",
            request_key=request_key,
            timeout_seconds=20,
            on_complete=completed,
        )

    def on_leave(self, *_args):
        for key in ("deposit_phone", "deposit_amount"):
            field = self.ids.get(key)
            if field:
                field.text = ""
        parent = getattr(super(), "on_leave", None)
        if callable(parent):
            return parent(*_args)




