from __future__ import annotations

from datetime import datetime, timezone

from kivy.lang import Builder
from kivy.metrics import dp
from kivy.properties import BooleanProperty, StringProperty
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.button import MDRaisedButton
from kivymd.uix.card import MDCard
from kivymd.uix.label import MDLabel

from core.screen_actions import ActionScreen
from core.popup_manager import show_confirm_dialog

KV = """
#:import dp kivy.metrics.dp
#:import sp kivy.metrics.sp
#:set BG (0.03, 0.04, 0.06, 1)
#:set SURFACE (0.08, 0.10, 0.14, 0.95)
#:set GOLD (0.94, 0.79, 0.46, 1)
#:set TEXT_MAIN (0.95, 0.95, 0.95, 1)
#:set TEXT_SUB (0.74, 0.76, 0.80, 1)

<AdminTransactionsScreen>:
    MDBoxLayout:
        orientation: "vertical"

        canvas.before:
            Color:
                rgba: app.ui_background
            Rectangle:
                pos: self.pos
                size: self.size

        MDBoxLayout:
            size_hint_y: None
            height: dp(54 * root.layout_scale)
            padding: [dp(16 * root.layout_scale), dp(14 * root.layout_scale), dp(16 * root.layout_scale), 0]

            MDLabel:
                text: "Transaction Monitor"
                font_style: "Title"
                font_size: sp(22 * root.text_scale)
                bold: True
                theme_text_color: "Custom"
                text_color: app.gold

            MDTextButton:
                text: "Back"
                theme_text_color: "Custom"
                text_color: app.gold
                on_release: root.go_back()

        MDBoxLayout:
            size_hint_y: None
            height: dp(44 * root.layout_scale)
            padding: [dp(16 * root.layout_scale), 0, dp(16 * root.layout_scale), 0]
            spacing: dp(8 * root.layout_scale)

            MDRaisedButton:
                text: "Refresh"
                on_release: root.load_transactions()

            MDRaisedButton:
                text: "All Transactions" if root.manual_mode else "Manual Orders"
                on_release: root.toggle_manual_orders()

            MDLabel:
                text: root.summary_text
                halign: "right"
                theme_text_color: "Custom"
                text_color: app.ui_text_secondary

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
                padding: [dp(16 * root.layout_scale), dp(10 * root.layout_scale), dp(16 * root.layout_scale), dp(16 * root.layout_scale)]
                spacing: dp(12 * root.layout_scale)

                MDCard:
                    md_bg_color: app.ui_surface
                    radius: [dp(18 * root.layout_scale)]
                    elevation: 0
                    padding: [dp(12 * root.layout_scale)] * 4
                    adaptive_height: True

                    MDBoxLayout:
                        orientation: "vertical"
                        adaptive_height: True
                        spacing: dp(8 * root.layout_scale)

                        MDLabel:
                            text: "Filters (optional)"
                            theme_text_color: "Custom"
                            text_color: app.gold
                            bold: True
                            adaptive_height: True

                        MDTextField:
                            id: user_id_field
                            hint_text: "User ID"
                            input_filter: "int"

                        MDTextField:
                            id: type_field
                            hint_text: "Type (e.g. funding, agent_withdrawal)"

                        MDTextField:
                            id: status_field
                            hint_text: "Status (e.g. completed, pending)"

                        MDRaisedButton:
                            text: "Apply Filters"
                            on_release: root.load_transactions()

                MDBoxLayout:
                    id: tx_list
                    orientation: "vertical"
                    adaptive_height: True
                    spacing: dp(10 * root.layout_scale)

                Widget:
                    size_hint_y: None
                    height: dp(8 * root.layout_scale)

        MDLabel:
            text: root.feedback_text
            theme_text_color: "Custom"
            text_color: root.feedback_color
            adaptive_height: True
            padding: [dp(16 * root.layout_scale), 0, dp(16 * root.layout_scale), dp(4 * root.layout_scale)]

        BottomNavBar:
            nav_variant: "admin"
            active_target: ""
            layout_scale: root.layout_scale
            text_scale: root.text_scale
            icon_scale: root.icon_scale
            bar_color: app.ui_surface
            active_color: app.gold
            inactive_color: app.ui_text_secondary
"""


class AdminTransactionsScreen(ActionScreen):
    summary_text = StringProperty("Loading...")
    manual_mode = BooleanProperty(False)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._loading = False
        self._action_busy = False

    def on_pre_enter(self):
        self.load_transactions()

    @staticmethod
    def _friendly_time(timestamp: str) -> str:
        raw = str(timestamp or "").strip()
        if not raw:
            return "—"
        try:
            dt_value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            now = datetime.now(timezone.utc)
            tx_day = dt_value.astimezone(timezone.utc).date()
            if tx_day == now.date():
                return dt_value.strftime("Today %H:%M")
            if (now.date() - tx_day).days == 1:
                return dt_value.strftime("Yesterday %H:%M")
            return dt_value.strftime("%d %b %H:%M")
        except Exception:
            return "—"

    def _build_tx_card(self, tx: dict) -> MDCard:
        layout_scale = float(self.layout_scale or 1.0)
        text_scale = float(self.text_scale or 1.0)

        tx_id = int(tx.get("id", 0) or 0)
        user_id = int(tx.get("user_id", 0) or 0)
        tx_type = str(tx.get("type", "") or "").strip()
        status = str(tx.get("status", "") or "").strip()
        currency = str(tx.get("currency", "GHS") or "GHS").upper()
        timestamp = str(tx.get("timestamp", "") or "").strip()
        amount = float(tx.get("amount", 0.0) or 0.0)
        positive = amount >= 0
        amount_color = [0.54, 0.82, 0.67, 1] if positive else [0.96, 0.47, 0.42, 1]

        card = MDCard(
            size_hint_y=None,
            height=dp(112 * layout_scale),
            radius=[dp(16 * layout_scale)],
            md_bg_color=[0.08, 0.10, 0.14, 0.95],
            elevation=0,
            padding=[dp(12 * layout_scale), dp(10 * layout_scale), dp(12 * layout_scale), dp(10 * layout_scale)],
        )
        content = MDBoxLayout(orientation="vertical", spacing=dp(6 * layout_scale))
        header = MDBoxLayout(orientation="horizontal", spacing=dp(8 * layout_scale))
        header.add_widget(
            MDLabel(
                text=f"#{tx_id}  {tx_type or 'transaction'}",
                theme_text_color="Custom",
                text_color=[0.95, 0.95, 0.95, 1],
                bold=True,
                font_size=f"{15.0 * text_scale:.1f}sp",
            )
        )
        header.add_widget(
            MDLabel(
                text=f"{amount:,.2f} {currency}",
                theme_text_color="Custom",
                text_color=amount_color,
                halign="right",
                bold=True,
                font_size=f"{13.5 * text_scale:.1f}sp",
                size_hint_x=None,
                width=dp(165 * layout_scale),
            )
        )
        content.add_widget(header)
        content.add_widget(
            MDLabel(
                text=f"User {user_id}   |   {status or 'pending'}   |   {self._friendly_time(timestamp)}",
                theme_text_color="Custom",
                text_color=[0.74, 0.76, 0.80, 1],
                font_size=f"{11.5 * text_scale:.1f}sp",
            )
        )
        card.add_widget(content)
        return card

    def toggle_manual_orders(self) -> None:
        self.manual_mode = not self.manual_mode
        self.load_transactions()

    def _empty_card(self, text: str) -> MDCard:
        scale = float(self.layout_scale or 1.0)
        card = MDCard(
            size_hint_y=None, height=dp(64 * scale),
            radius=[dp(14 * scale)], md_bg_color=[0.08, 0.10, 0.14, 0.95], elevation=0,
        )
        card.add_widget(MDLabel(
            text=text, theme_text_color="Custom", text_color=[0.74, 0.76, 0.80, 1],
            halign="center", valign="middle", font_size=f"{13 * float(self.text_scale or 1):.1f}sp",
        ))
        return card

    def _build_manual_order_card(self, order: dict) -> MDCard:
        scale = float(self.layout_scale or 1.0)
        text_scale = float(self.text_scale or 1.0)
        order_id = int(order.get("id") or 0)
        kind = "Bill payment" if str(order.get("type") or "") == "BILL_PAYMENT" else "Data bundle"
        amount = float(order.get("amount") or 0)
        currency = str(order.get("currency") or "GHS").upper()
        details = []
        if kind == "Bill payment":
            details.append(str(order.get("biller") or "Bill").strip()[:36])
            details.append(f"Account: {str(order.get('account_number') or '—')[:28]}")
        else:
            details.append(" ".join(part for part in [
                str(order.get("network") or "").upper(),
                str(order.get("bundle") or ""),
            ]).strip() or "Data bundle")
            details.append(f"Number: {str(order.get('phone') or '—')[:18]}")
        name = str(order.get("user_name") or "").strip()[:36] or f"User {order.get('user_id', '—')}"
        reference = str(order.get("reference") or f"TX-{order_id}")[:38]

        card = MDCard(
            size_hint_y=None, height=dp(188 * scale),
            radius=[dp(16 * scale)], md_bg_color=[0.08, 0.10, 0.14, 0.95], elevation=0,
            padding=[dp(12 * scale), dp(10 * scale), dp(12 * scale), dp(8 * scale)],
        )
        content = MDBoxLayout(orientation="vertical", spacing=dp(4 * scale))
        content.add_widget(MDLabel(
            text=f"{kind}  ·  {amount:,.2f} {currency}",
            theme_text_color="Custom", text_color=[0.95, 0.95, 0.95, 1], bold=True,
            font_size=f"{14 * text_scale:.1f}sp", size_hint_y=None, height=dp(24 * scale),
        ))
        content.add_widget(MDLabel(
            text=f"{name}  ·  {self._friendly_time(str(order.get('created_at') or ''))}",
            theme_text_color="Custom", text_color=[0.74, 0.76, 0.80, 1],
            font_size=f"{11 * text_scale:.1f}sp", size_hint_y=None, height=dp(19 * scale),
        ))
        for line in details:
            content.add_widget(MDLabel(
                text=line, theme_text_color="Custom", text_color=[0.84, 0.85, 0.87, 1],
                font_size=f"{11 * text_scale:.1f}sp", size_hint_y=None, height=dp(18 * scale),
                shorten=True, shorten_from="right",
            ))
        content.add_widget(MDLabel(
            text=f"Ref: {reference}", theme_text_color="Custom",
            text_color=[0.74, 0.76, 0.80, 1], font_size=f"{10.5 * text_scale:.1f}sp",
            size_hint_y=None, height=dp(18 * scale), shorten=True, shorten_from="right",
        ))
        actions = MDBoxLayout(orientation="horizontal", spacing=dp(8 * scale), size_hint_y=None, height=dp(40 * scale))
        complete = MDRaisedButton(
            text="Mark complete", size_hint_x=0.58,
            on_release=lambda *_: self._confirm_manual_action(order_id, "completed"),
        )
        fail = MDRaisedButton(
            text="Fail & refund", size_hint_x=0.42,
            on_release=lambda *_: self._confirm_manual_action(order_id, "failed"),
        )
        actions.add_widget(complete)
        actions.add_widget(fail)
        content.add_widget(actions)
        card.add_widget(content)
        return card

    def _confirm_manual_action(self, order_id: int, new_status: str) -> None:
        if self._action_busy:
            return
        completing = new_status == "completed"
        show_confirm_dialog(
            self,
            title="Complete manual order" if completing else "Fail and refund",
            message=(
                "Confirm the service was delivered before marking this order complete."
                if completing else
                "This will mark the order failed and return the reserved amount to its original balance."
            ),
            confirm_label="Confirm complete" if completing else "Fail & refund",
            on_confirm=lambda: self._submit_manual_action(order_id, new_status),
        )

    def _submit_manual_action(self, order_id: int, new_status: str) -> None:
        if self._action_busy:
            return
        self._action_busy = True
        self._set_feedback("Updating order…", "info")

        def completed(ok: bool, payload: object) -> None:
            self._action_busy = False
            if ok and isinstance(payload, dict):
                message = str(payload.get("message") or "Order status updated.")
                self._show_popup("Order updated", message)
                self.load_transactions()
                return
            detail = self._extract_detail(payload) or "Unable to update this order."
            self._set_feedback(detail, "error")
            self._show_popup("Order update", detail)

        self._request_async(
            "POST",
            f"/admin/manual-orders/{order_id}/status",
            payload={"status": new_status},
            callback=completed,
        )

    def _render_manual_orders(self, ok: bool, payload: object) -> None:
        self._loading = False
        container = self.ids.tx_list
        container.clear_widgets()
        if ok and isinstance(payload, list):
            self.summary_text = f"{len(payload)} pending"
            if not payload:
                container.add_widget(self._empty_card("No manual orders are waiting."))
                self._set_feedback("Manual order queue is up to date.", "info")
                return
            for order in payload[:100]:
                if isinstance(order, dict):
                    container.add_widget(self._build_manual_order_card(order))
            self._set_feedback("Pending manual orders loaded.", "info")
            return
        detail = self._extract_detail(payload) or "Unable to load manual orders."
        self.summary_text = "Load failed"
        self._set_feedback(detail, "error")
        self._show_popup("Manual orders", detail)

    def _render_transactions(self, ok: bool, payload: object) -> None:
        self._loading = False
        container = self.ids.tx_list
        container.clear_widgets()
        if ok and isinstance(payload, list):
            self.summary_text = f"{len(payload)} tx"
            if not payload:
                container.add_widget(self._empty_card("No transactions found for the selected filters."))
                self._set_feedback("No results.", "info")
                return
            for tx in payload[:80]:
                if isinstance(tx, dict):
                    container.add_widget(self._build_tx_card(tx))
            self._set_feedback("Transactions loaded.", "info")
            return
        detail = self._extract_detail(payload) or "Unable to load transactions."
        self.summary_text = "Sync failed"
        self._set_feedback(detail, "error")
        self._show_popup("Transactions", detail)

    def load_transactions(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._set_feedback("Loading manual orders…" if self.manual_mode else "Loading transactions…", "info")
        if self.manual_mode:
            self._request_async(
                "GET", "/admin/manual-orders",
                callback=self._render_manual_orders,
                timeout=18,
            )
            return

        params: dict[str, object] = {}
        user_id_raw = str(getattr(self.ids.user_id_field, "text", "") or "").strip()
        if user_id_raw.isdigit():
            params["user_id"] = int(user_id_raw)
        tx_type = str(getattr(self.ids.type_field, "text", "") or "").strip()
        if tx_type:
            params["type"] = tx_type
        tx_status = str(getattr(self.ids.status_field, "text", "") or "").strip()
        if tx_status:
            params["status"] = tx_status
        self._request_async(
            "GET", "/admin/transactions", params=params or None,
            callback=self._render_transactions, timeout=18,
        )


Builder.load_string(KV)
