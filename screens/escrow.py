from __future__ import annotations

from datetime import datetime
from threading import Thread

from kivy.clock import Clock
from kivy.metrics import dp
from kivy.lang import Builder
from kivy.properties import BooleanProperty, StringProperty
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.button import MDFillRoundFlatIconButton
from kivymd.uix.card import MDCard
from kivymd.uix.label import MDLabel

from core.screen_actions import ActionScreen
from utils.network import normalize_ghana_number
from utils.formatter import safe_float

MIN_ESCROW_DEAL_GHS = 20.0
ESCROW_CREATE_FEE_GHS = 5.0
ESCROW_RELEASE_FEE_GHS = 5.0

DEFAULT_ESCROW_SUBTITLE = "Hold funds securely until a deal is complete."
DEFAULT_ESCROW_SUMMARY = "No escrow deals yet."
DEFAULT_LATEST_DEAL_TITLE = "No recent deal"
DEFAULT_LATEST_DEAL_SUBTITLE = ""
DEFAULT_ESCROW_FEEDBACK = ""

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
<EscrowScreen>:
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
                    height: dp(52 * root.layout_scale)

                    MDLabel:
                        text: root.page_title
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
                    height: dp(152 * root.layout_scale)
                    padding: [dp(14 * root.layout_scale)] * 4

                    MDBoxLayout:
                        orientation: "vertical"
                        spacing: dp(4 * root.layout_scale)

                        MDLabel:
                            text: "Protected escrow deals"
                            theme_text_color: "Custom"
                            text_color: TEXT_MAIN

                        MDLabel:
                            text: root.held_balance_display
                            font_style: "Headline"
                            bold: True
                            theme_text_color: "Custom"
                            text_color: GOLD
                            font_size: sp(28 * root.text_scale)

                        MDLabel:
                            text: root.deal_status_text
                            theme_text_color: "Custom"
                            text_color: [0.80, 0.92, 0.80, 1]
                            font_size: sp(12 * root.text_scale)

                        MDLabel:
                            text: root.latest_deal_title
                            theme_text_color: "Custom"
                            text_color: TEXT_MAIN
                            bold: True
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
                        adaptive_height: True
                        spacing: dp(9 * root.layout_scale)

                        MDLabel:
                            text: "Your escrow deals"
                            bold: True
                            theme_text_color: "Custom"
                            text_color: GOLD
                            adaptive_height: True

                        MDBoxLayout:
                            id: escrow_deals_list
                            orientation: "vertical"
                            adaptive_height: True
                            spacing: dp(8 * root.layout_scale)

                        MDLabel:
                            id: escrow_deals_empty
                            text: "No deals to show yet."
                            theme_text_color: "Custom"
                            text_color: TEXT_SUB
                            adaptive_height: True

                MDCard:
                    radius: [dp(20 * root.layout_scale)]
                    md_bg_color: SURFACE
                    elevation: 0
                    padding: [dp(14 * root.layout_scale)] * 4
                    adaptive_height: True

                    MDBoxLayout:
                        orientation: "vertical"
                        adaptive_height: True
                        spacing: dp(9 * root.layout_scale)

                        MDLabel:
                            text: "Start a protected escrow deal"
                            bold: True
                            theme_text_color: "Custom"
                            text_color: GOLD

                        MDLabel:
                            text: "GHS 5.00 creation fee; GHS 5.00 release fee."
                            theme_text_color: "Custom"
                            text_color: TEXT_SUB
                            font_size: sp(12 * root.text_scale)
                            adaptive_height: True

                        MDTextField:
                            id: recipient_wallet_id
                            hint_text: "Recipient MoMo number"
                            mode: "rectangle"

                        MDTextField:
                            id: escrow_amount
                            hint_text: "Escrow amount in GHS"
                            mode: "rectangle"
                            input_filter: "float"

                        MDTextField:
                            id: escrow_description
                            hint_text: "Deal note or delivery summary"
                            mode: "rectangle"

                        MDTextField:
                            id: escrow_create_pin
                            hint_text: "Your 4-digit transaction PIN"
                            mode: "rectangle"
                            password: True
                            input_filter: "int"
                            max_text_length: 4

                        MDFillRoundFlatIconButton:
                            text: "Create Escrow Deal"
                            icon: "shield-lock-outline"
                            md_bg_color: GOLD_SOFT
                            text_color: BG
                            size_hint_y: None
                            height: dp(50 * root.layout_scale)
                            disabled: root.escrow_busy
                            on_release: root.create_escrow()

                MDCard:
                    radius: [dp(20 * root.layout_scale)]
                    md_bg_color: SURFACE
                    elevation: 0
                    padding: [dp(14 * root.layout_scale)] * 4
                    adaptive_height: True

                    MDBoxLayout:
                        orientation: "vertical"
                        adaptive_height: True
                        spacing: dp(9 * root.layout_scale)

                        MDLabel:
                            text: "Approve a release"
                            bold: True
                            theme_text_color: "Custom"
                            text_color: GOLD

                        MDLabel:
                            text: "Funds move only after both participants approve. Either participant can freeze a deal for review."
                            theme_text_color: "Custom"
                            text_color: TEXT_SUB
                            font_size: sp(12 * root.text_scale)
                            adaptive_height: True

                        MDTextField:
                            id: escrow_approval_pin
                            hint_text: "Your 4-digit transaction PIN"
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

                            MDFillRoundFlatIconButton:
                                text: "Refresh Deals"
                                icon: "refresh"
                                md_bg_color: SURFACE_SOFT
                                text_color: TEXT_MAIN
                                size_hint_y: None
                                height: dp(48 * root.layout_scale)
                                disabled: root.escrow_busy
                                on_release: root.load_deals()

                Widget:
                    size_hint_y: None
                    height: dp(8 * root.layout_scale)

        BottomNavBar:
            nav_variant: "default"
            active_target: "escrow"
            layout_scale: root.layout_scale
            text_scale: root.text_scale
            icon_scale: root.icon_scale
            bar_color: app.ui_surface
            active_color: app.gold
            inactive_color: app.ui_text_secondary
"""


class EscrowScreen(ActionScreen):
    escrow_busy = BooleanProperty(False)
    page_title = StringProperty("Escrow Dashboard")
    page_subtitle = StringProperty(DEFAULT_ESCROW_SUBTITLE)
    held_balance_display = StringProperty("GHS 0.00")
    deal_status_text = StringProperty("No active deals yet.")
    fee_note_text = StringProperty(
        "You pay GHS 5.00 when you create a deal. The recipient pays GHS 5.00 only when funds are released."
    )
    release_note_text = StringProperty(
        "Release funds only after you confirm delivery, service completion, or inspection approval."
    )
    latest_deal_title = StringProperty(DEFAULT_LATEST_DEAL_TITLE)
    latest_deal_subtitle = StringProperty(DEFAULT_LATEST_DEAL_SUBTITLE)
    escrow_summary = StringProperty(DEFAULT_ESCROW_SUMMARY)

    def on_enter(self, *_args):
        if not str(self.feedback_text or "").strip():
            self._set_feedback(DEFAULT_ESCROW_FEEDBACK, "info")
        Clock.schedule_once(lambda _dt: self.load_deals(notify_popup=False), 0)

    def on_leave(self, *_args):
        for field_name in ("escrow_create_pin", "escrow_approval_pin"):
            field = self.ids.get(field_name)
            if field is not None:
                field.text = ""

    @staticmethod
    def _parse_float(raw: str) -> float:
        try:
            return float(str(raw or "").strip())
        except Exception:
            return 0.0

    @staticmethod
    def _parse_int(raw: str) -> int:
        try:
            return int(str(raw or "").strip())
        except Exception:
            return 0

    @staticmethod
    def _format_money(amount: float) -> str:
        return f"GHS {safe_float(amount):,.2f}"

    @staticmethod
    def _format_date_label(raw_value: str | None) -> str:
        value = str(raw_value or "").strip()
        if not value:
            return "Date not available"
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt.strftime("%d %b %Y")
        except Exception:
            return "Date unavailable"

    def _request_escrow_async(self, method, path, *, payload=None, on_complete):
        if self.escrow_busy:
            return False
        self.escrow_busy = True

        def worker():
            try:
                result = self._request(method, path, payload=payload)
            except Exception:
                result = (False, {"detail": "Unable to complete the escrow request."})
            Clock.schedule_once(lambda _dt: self._finish_escrow_request(result, on_complete), 0)

        try:
            Thread(target=worker, daemon=True).start()
        except Exception:
            self.escrow_busy = False
            self._show_popup("Escrow Unavailable", "We couldn't start that request. Please try again.")
            self._finish_pull_refresh()
            return False
        return True

    def _finish_escrow_request(self, result, on_complete):
        self.escrow_busy = False
        try:
            on_complete(result)
        except Exception:
            self._show_popup("Escrow Update", "We couldn't display the latest escrow update. Please refresh and try again.")
        finally:
            self._finish_pull_refresh()

    def _reset_dashboard_copy(self) -> None:
        self.held_balance_display = "GHS 0.00"
        self.deal_status_text = "No active deals yet."
        self.latest_deal_title = DEFAULT_LATEST_DEAL_TITLE
        self.latest_deal_subtitle = DEFAULT_LATEST_DEAL_SUBTITLE
        self.escrow_summary = DEFAULT_ESCROW_SUMMARY
        deals_list = self.ids.get("escrow_deals_list")
        if deals_list is not None:
            deals_list.clear_widgets()
        empty = self.ids.get("escrow_deals_empty")
        if empty is not None:
            empty.opacity = 1

    @staticmethod
    def _friendly_escrow_error(detail: str) -> str:
        message = str(detail or "").strip()
        normalized = message.lower()
        if "please sign in to continue" in normalized:
            return "Please sign in before creating or managing escrow deals."
        if "pin verification is temporarily locked" in normalized:
            return "Too many incorrect PIN attempts. Please wait a few minutes before trying again."
        if "transaction pin was not accepted" in normalized or "4-digit transaction pin" in normalized:
            return "That transaction PIN was not accepted. Check it and try again."
        if "recipient_wallet_id" in normalized and "required" in normalized:
            return "Recipient MoMo number is required."
        if "recipient_wallet_id" in normalized and "valid 10-digit registered number" in normalized:
            return "Enter a valid 10-digit verified Ghana MoMo number."
        if "recipient not found" in normalized:
            return "Recipient not found. Use an active verified MoMo number."
        if "minimum escrow deal amount is ghs 20.00" in normalized:
            return "Minimum escrow deal amount is GHS 20.00."
        if "deal amount must exceed ghs" in normalized:
            return "Increase the deal amount so the recipient still receives a positive payout after the release fee."
        if "different user" in normalized:
            return "You cannot open escrow with your own MoMo number."
        if "insufficient available balance" in normalized or "insufficient balance" in normalized:
            return "Insufficient balance. You need the deal amount plus the fixed GHS 5.00 creation fee."
        if "deal already released" in normalized:
            return "This escrow deal was already released."
        if "already under dispute" in normalized or "under review" in normalized:
            return "This escrow deal is frozen for review. Funds remain protected."
        if "under dispute" in normalized:
            return "This escrow deal is under dispute and cannot be released right now."
        if "deal not found" in normalized:
            return "We could not find that escrow deal. Refresh your list and try again."
        if "valid 10-digit" in normalized:
            return "Enter a valid 10-digit verified Ghana MoMo number."
        return "We couldn't complete that escrow request. Check your details and try again."

    def _apply_deal_snapshot(self, deals: list[dict]) -> None:
        deals = [deal for deal in deals if isinstance(deal, dict)]
        if not deals:
            self._reset_dashboard_copy()
            return

        active_deals = []
        released_deals = []
        disputed_deals = []
        for deal in deals:
            status_value = str(deal.get("status", "active") or "active").strip().lower()
            if status_value == "released" or status_value.startswith("resolved_to_"):
                released_deals.append(deal)
            elif status_value == "disputed":
                disputed_deals.append(deal)
            else:
                active_deals.append(deal)

        settled_statuses = {"released", "resolved_to_sender", "resolved_to_recipient"}
        held_deals = [item for item in deals if str(item.get("status", "active")).lower() not in settled_statuses]
        held_total = sum(safe_float(item.get("amount")) for item in held_deals)
        self.held_balance_display = self._format_money(held_total)
        self.deal_status_text = (
            f"{len(active_deals)} active, {len(released_deals)} released, {len(disputed_deals)} disputed."
        )

        latest = deals[0]
        latest_id = self._parse_int(latest.get("deal_id"))
        latest_status = str(latest.get("status", "active") or "active").strip().title()
        latest_amount = safe_float(latest.get("amount"))
        latest_date = self._format_date_label(latest.get("created_at"))

        self.latest_deal_title = f"Latest #{latest_id if latest_id > 0 else '-'} · {latest_status}"
        self.latest_deal_subtitle = f"{self._format_money(latest_amount)} · {latest_date}"
        self.escrow_summary = f"{len(deals)} deal(s) · {self._format_money(held_total)} protected"
        self._render_deal_cards(deals)

    @staticmethod
    def _masked_party(name, number) -> str:
        safe_name = str(name or "Participant").strip()[:48]
        safe_number = str(number or "Not available").strip()
        return f"{safe_name} · {safe_number}"

    def _render_deal_cards(self, deals: list[dict]) -> None:
        container = self.ids.get("escrow_deals_list")
        empty = self.ids.get("escrow_deals_empty")
        if container is None:
            return
        container.clear_widgets()
        if empty is not None:
            empty.opacity = 0 if deals else 1
        for deal in deals[:50]:
            deal_id = self._parse_int(deal.get("deal_id"))
            status_value = str(deal.get("status", "active") or "active").lower()
            role = str(deal.get("role", "sender") or "sender").lower()
            amount = safe_float(deal.get("amount"))
            create_fee = safe_float(deal.get("create_fee", deal.get("fee")))
            release_fee = safe_float(deal.get("release_fee"))
            receiver_net = safe_float(deal.get("receiver_net_amount"))
            approvals = deal.get("release_approvals") if isinstance(deal.get("release_approvals"), dict) else {}
            sender_ok, receiver_ok = bool(approvals.get("sender")), bool(approvals.get("recipient"))
            counterpart = (
                self._masked_party(deal.get("recipient_name"), deal.get("recipient_wallet_id"))
                if role == "sender"
                else self._masked_party(deal.get("sender_name"), deal.get("sender_number"))
            )
            role_label = "Incoming escrow" if role == "recipient" else "Outgoing escrow"
            status_label = {
                "active": "Protected · awaiting completion",
                "release_pending": "Release approval in progress",
                "disputed": "Frozen · under review",
                "released": "Released",
                "resolved_to_sender": "Resolved · sender credited",
                "resolved_to_recipient": "Resolved · receiver credited",
            }.get(status_value, status_value.replace("_", " ").title())
            approvals_label = f"Sender: {'Approved' if sender_ok else 'Pending'} · Receiver: {'Approved' if receiver_ok else 'Pending'}"
            created = self._format_date_label(deal.get("created_at"))
            description = str(deal.get("description") or "Protected deal").strip()[:120]
            detail_text = (
                f"{role_label}  ·  Deal #{deal_id}\n"
                f"{self._format_money(amount)} protected\n"
                f"Creation fee: {self._format_money(create_fee)}  ·  Release fee: {self._format_money(release_fee)}\n"
                f"Receiver gets: {self._format_money(receiver_net)}\n"
                f"With: {counterpart}\n{description}\n{status_label}\n{approvals_label}  ·  {created}"
            )
            card = MDCard(
                orientation="vertical",
                adaptive_height=True,
                size_hint_y=None,
                padding=[dp(12), dp(10), dp(12), dp(10)],
                spacing=dp(8),
                radius=[dp(14)] * 4,
                md_bg_color=(0.11, 0.13, 0.17, 1),
                elevation=0,
            )
            label = MDLabel(
                text=detail_text,
                adaptive_height=True,
                size_hint_y=None,
                theme_text_color="Custom",
                text_color=(0.94, 0.95, 0.97, 1),
                font_size="13sp",
            )
            card.add_widget(label)
            if status_value in {"active", "release_pending"}:
                actions = MDBoxLayout(
                    orientation="horizontal",
                    adaptive_height=True,
                    size_hint_y=None,
                    spacing=dp(8),
                )
                approve = MDFillRoundFlatIconButton(
                    text="Approved" if bool(deal.get("my_release_approved")) else "Approve release",
                    icon="check-decagram-outline",
                    md_bg_color=(0.94, 0.79, 0.46, 1),
                    text_color=(0.03, 0.04, 0.06, 1),
                    size_hint_x=0.62,
                    size_hint_y=None,
                    height=dp(42),
                    disabled=self.escrow_busy or bool(deal.get("my_release_approved")),
                    font_size="12sp",
                )
                approve.bind(on_release=lambda _button, item_id=deal_id: self.approve_escrow_release(item_id))
                dispute = MDFillRoundFlatIconButton(
                    text="Dispute",
                    icon="alert-outline",
                    md_bg_color=(0.27, 0.16, 0.16, 1),
                    text_color=(1, 0.82, 0.78, 1),
                    size_hint_x=0.38,
                    size_hint_y=None,
                    height=dp(42),
                    disabled=self.escrow_busy,
                    font_size="12sp",
                )
                dispute.bind(on_release=lambda _button, item_id=deal_id: self.dispute_escrow(item_id))
                actions.add_widget(approve)
                actions.add_widget(dispute)
                card.add_widget(actions)
            container.add_widget(card)

    def create_escrow(self):
        recipient_wallet_id = normalize_ghana_number(self.ids.recipient_wallet_id.text.strip())
        amount = self._parse_float(self.ids.escrow_amount.text)
        description = str(self.ids.escrow_description.text or "").strip()
        pin = str(self.ids.escrow_create_pin.text or "").strip()

        if not recipient_wallet_id or len(recipient_wallet_id) != 10 or not recipient_wallet_id.isdigit():
            self._set_feedback("Enter a valid 10-digit verified Ghana MoMo number.", "error")
            self._show_popup("Invalid Recipient", "Please enter a valid 10-digit verified Ghana MoMo number.")
            return
        if amount < MIN_ESCROW_DEAL_GHS:
            self._set_feedback("Enter an escrow amount of at least GHS 20.00.", "error")
            self._show_popup("Invalid Amount", f"Minimum escrow deal amount is {self._format_money(MIN_ESCROW_DEAL_GHS)}.")
            return
        if len(pin) != 4 or not pin.isdigit():
            self._set_feedback("Enter your 4-digit transaction PIN to create this protected deal.", "error")
            self._show_popup("PIN Required", "Enter your 4-digit transaction PIN to create the escrow deal.")
            return

        create_fee = ESCROW_CREATE_FEE_GHS
        release_fee = ESCROW_RELEASE_FEE_GHS
        total_debit = round(amount + create_fee, 2)
        receiver_net = max(round(amount - release_fee, 2), 0.0)
        self._set_feedback(
            (
                f"Creating escrow deal. Total debit now: {self._format_money(total_debit)}. "
                f"Recipient will receive {self._format_money(receiver_net)} after the release fee."
            ),
            "info",
        )

        return self._request_escrow_async(
            "POST",
            "/transactions/escrow/create",
            payload={
                "recipient_wallet_id": recipient_wallet_id,
                "amount": amount,
                "description": description or None,
                "pin": pin,
            },
            on_complete=lambda result: self._finish_create_escrow(
                result, amount, create_fee, receiver_net
            ),
        )
        self.ids.escrow_create_pin.text = ""

    def _finish_create_escrow(self, result, amount, create_fee, receiver_net):
        ok, payload = result
        if ok and isinstance(payload, dict):
            deal_id = self._parse_int(payload.get("id", 0))
            message = (
                f"Escrow deal created successfully.\n"
                f"Amount protected: {self._format_money(amount)}\n"
                f"Creation fee charged now: {self._format_money(create_fee)}\n"
                f"Recipient net on release: {self._format_money(receiver_net)}"
            )
            if deal_id > 0:
                message = f"Deal #{deal_id} created successfully.\n{message.splitlines()[1]}\n{message.splitlines()[2]}\n{message.splitlines()[3]}"
            self.ids.escrow_amount.text = ""
            self.ids.escrow_description.text = ""
            self.ids.escrow_create_pin.text = ""
            self._set_feedback("Escrow deal created successfully.", "success")
            self._show_popup("Escrow Created", message)
            self.load_deals(notify_popup=False)
            return

        detail = self._extract_detail(payload)
        friendly = self._friendly_escrow_error(detail)
        self._set_feedback(friendly, "error")
        self._show_popup("Escrow Creation Failed", friendly)

    def load_deals(self, notify_popup: bool = True):
        return self._request_escrow_async(
            "GET",
            "/transactions/escrow/deals",
            on_complete=lambda result: self._finish_load_deals(result, notify_popup),
        )

    def _finish_load_deals(self, result, notify_popup: bool):
        ok, payload = result
        if ok and isinstance(payload, list):
            deals = [deal for deal in payload if isinstance(deal, dict)]
            self._apply_deal_snapshot(deals)
            if notify_popup:
                message = (
                    f"{len(deals)} deal(s) found. {self._format_money(sum(safe_float(item.get('amount')) for item in deals if str(item.get('status', 'active')).lower() != 'released'))} currently protected."
                    if deals else "No escrow deals found yet."
                )
                self._show_popup("Escrow Updated", message)
            return

        detail = self._extract_detail(payload) or "Unable to load escrow deals."
        friendly = self._friendly_escrow_error(detail)
        if notify_popup:
            self._show_popup("Escrow Sync Error", friendly)

    def approve_escrow_release(self, deal_id: int):
        pin_field = self.ids.get("escrow_approval_pin")
        pin = str(pin_field.text or "").strip() if pin_field is not None else ""
        if len(pin) != 4 or not pin.isdigit():
            self._set_feedback("Enter your 4-digit transaction PIN to approve release.", "error")
            self._show_popup("PIN Required", "Enter your 4-digit transaction PIN to approve this release.")
            return
        if pin_field is not None:
            pin_field.text = ""
        self._set_feedback("Recording your approval. Funds stay protected until both parties approve.", "info")
        return self._request_escrow_async(
            "POST",
            f"/transactions/escrow/{deal_id}/approve-release",
            payload={"pin": pin},
            on_complete=lambda result: self._finish_approve_release(result, deal_id),
        )

    def _finish_approve_release(self, result, deal_id):
        ok, payload = result
        if ok and isinstance(payload, dict):
            released = str(payload.get("status", "")).lower() == "released"
            receiver_net = safe_float(payload.get("receiver_net_amount"))
            if released:
                message = f"Both participants approved deal #{deal_id}. {self._format_money(receiver_net)} was released to the receiver."
                self._set_feedback("Both approvals are complete; the escrow payout was recorded.", "success")
                self._show_popup("Escrow Released", message)
            else:
                approvals = payload.get("release_approvals") if isinstance(payload.get("release_approvals"), dict) else {}
                sender = "approved" if approvals.get("sender") else "waiting"
                receiver = "approved" if approvals.get("recipient") else "waiting"
                self._set_feedback("Your approval is recorded. Funds remain protected until the other participant approves.", "success")
                self._show_popup("Approval Recorded", f"Deal #{deal_id}\nSender: {sender} · Receiver: {receiver}\nReceiver payout: {self._format_money(receiver_net)}")
            self.load_deals(notify_popup=False)
            return

        detail = self._extract_detail(payload)
        friendly = self._friendly_escrow_error(detail)
        self._set_feedback(friendly, "error")
        self._show_popup("Escrow Approval Failed", friendly)

    def dispute_escrow(self, deal_id: int):
        self._set_feedback("Freezing the deal for review...", "info")
        return self._request_escrow_async(
            "POST",
            f"/transactions/escrow/{deal_id}/dispute",
            on_complete=lambda result: self._finish_dispute_escrow(result, deal_id),
        )

    def _finish_dispute_escrow(self, result, deal_id: int):
        ok, payload = result
        if ok and isinstance(payload, dict) and str(payload.get("status", "")).lower() == "disputed":
            self._set_feedback("Deal frozen. Funds remain protected while the issue is reviewed.", "success")
            self._show_popup("Deal Frozen", f"Escrow deal #{deal_id} is frozen for review. Funds cannot be released while disputed.")
            self.load_deals(notify_popup=False)
            return
        friendly = self._friendly_escrow_error(self._extract_detail(payload))
        self._set_feedback(friendly, "error")
        self._show_popup("Could Not Freeze Deal", friendly)


Builder.load_string(KV)
