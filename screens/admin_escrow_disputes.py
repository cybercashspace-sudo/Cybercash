from __future__ import annotations

from kivy.lang import Builder
from kivy.metrics import dp
from kivy.uix.textinput import TextInput
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.button import MDRaisedButton
from kivymd.uix.card import MDCard
from kivymd.uix.label import MDLabel

from core.popup_manager import show_confirm_dialog
from core.screen_actions import ActionScreen


KV = """
#:import dp kivy.metrics.dp
#:import sp kivy.metrics.sp

<AdminEscrowDisputesScreen>:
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
            padding: [dp(16 * root.layout_scale), dp(10 * root.layout_scale), dp(16 * root.layout_scale), 0]
            MDLabel:
                text: "Escrow Disputes"
                font_style: "Title"
                font_size: sp(21 * root.text_scale)
                bold: True
                theme_text_color: "Custom"
                text_color: app.gold
            MDTextButton:
                text: "Back"
                theme_text_color: "Custom"
                text_color: app.gold
                on_release: root.go_back()

        PullRefreshScrollView:
            root_layout: root
            refresh_callback: root.load_disputes
            spinner_color: app.gold
            circle_color: app.ui_background
            do_scroll_x: False
            bar_width: 0
            MDBoxLayout:
                id: dispute_list
                orientation: "vertical"
                adaptive_height: True
                spacing: dp(10 * root.layout_scale)
                padding: [dp(14 * root.layout_scale), dp(10 * root.layout_scale), dp(14 * root.layout_scale), dp(16 * root.layout_scale)]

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


class AdminEscrowDisputesScreen(ActionScreen):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._loading_disputes = False
        self._resolving_deals: set[int] = set()

    def on_pre_enter(self, *_args):
        self.load_disputes()

    def pull_to_refresh(self):
        self.load_disputes()

    def load_disputes(self, *_args):
        if self._loading_disputes:
            return
        self._loading_disputes = True
        self._set_feedback("Loading disputed deals…", "info")
        self._request_async("GET", "/admin/escrow/disputes", callback=self._finish_load)

    def _finish_load(self, ok, payload):
        self._loading_disputes = False
        if not ok or not isinstance(payload, dict):
            self._set_feedback("Couldn't load escrow disputes. Please refresh and try again.", "warning")
            return
        disputes = payload.get("disputes")
        disputes = [item for item in disputes if isinstance(item, dict)] if isinstance(disputes, list) else []
        container = self.ids.get("dispute_list")
        if container is None:
            return
        container.clear_widgets()
        if not disputes:
            container.add_widget(MDLabel(
                text="No escrow disputes need review.", adaptive_height=True,
                halign="center", theme_text_color="Custom", text_color=(0.74, 0.76, 0.80, 1),
            ))
            self._set_feedback("All escrow deals are settled or awaiting agreement.", "success")
            return
        for dispute in disputes[:100]:
            container.add_widget(self._build_dispute_card(dispute))
        self._set_feedback(f"{len(disputes)} dispute(s) awaiting admin review.", "info")

    @staticmethod
    def _participant_text(participant):
        if not isinstance(participant, dict):
            return "Participant"
        name = str(participant.get("name") or "Participant").strip()[:60]
        number = str(participant.get("number") or "").strip()[:20]
        return f"{name} · {number}" if number else name

    def _build_dispute_card(self, item):
        layout_scale = float(self.layout_scale or 1.0)
        card = MDCard(
            orientation="vertical", adaptive_height=True, size_hint_y=None,
            padding=[dp(12 * layout_scale)] * 4, spacing=dp(7 * layout_scale),
            radius=[dp(16 * layout_scale)] * 4, md_bg_color=(0.08, 0.10, 0.14, 0.98), elevation=0,
        )
        deal_id = int(item.get("deal_id") or 0)
        amount = float(item.get("amount") or 0)
        sender = self._participant_text(item.get("sender"))
        recipient = self._participant_text(item.get("recipient"))
        reason = str(item.get("reason") or "Review requested")[:240]
        details = MDLabel(
            text=f"Deal #{deal_id} · GHS {amount:,.2f}\nSender: {sender}\nRecipient: {recipient}\nDispute: {reason}",
            adaptive_height=True, theme_text_color="Custom", text_color=(0.94, 0.95, 0.97, 1),
            font_size=f"{13 * float(self.text_scale or 1.0):.1f}sp",
        )
        card.add_widget(details)
        note = TextInput(
            hint_text="Admin review note (required)", multiline=False, size_hint_y=None,
            height=dp(42 * layout_scale), font_size=f"{13 * float(self.text_scale or 1.0):.1f}sp",
            background_color=(0.13, 0.15, 0.19, 1), foreground_color=(1, 1, 1, 1),
            hint_text_color=(0.7, 0.72, 0.76, 1), padding=[dp(10), dp(10)],
        )
        card.add_widget(note)
        actions = MDBoxLayout(orientation="horizontal", adaptive_height=True, spacing=dp(8 * layout_scale))
        for winner, label in (("sender", "Credit sender"), ("recipient", "Credit receiver")):
            button = MDRaisedButton(text=label, size_hint_x=0.5, size_hint_y=None, height=dp(42 * layout_scale))
            button.bind(on_release=lambda _button, d=deal_id, w=winner, field=note: self.confirm_resolution(d, w, field.text))
            actions.add_widget(button)
        card.add_widget(actions)
        return card

    def confirm_resolution(self, deal_id: int, winner: str, reason: str):
        reason = " ".join(str(reason or "").split())[:240]
        if len(reason) < 3:
            self._show_popup("Add a review note", "Enter a short reason for this escrow decision before continuing.")
            return
        winner_label = "sender" if winner == "sender" else "receiver"
        show_confirm_dialog(
            self,
            title="Resolve escrow dispute?",
            message=f"This will transfer the full GHS escrow amount to the selected {winner_label}. This action cannot be reversed.",
            confirm_label="Resolve dispute",
            on_confirm=lambda: self.resolve_dispute(deal_id, winner, reason),
        )

    def resolve_dispute(self, deal_id: int, winner: str, reason: str):
        if deal_id in self._resolving_deals:
            return
        self._resolving_deals.add(deal_id)
        self._set_feedback(f"Resolving escrow deal #{deal_id}…", "info")
        self._request_async(
            "POST", f"/admin/escrow/disputes/{deal_id}/resolve",
            payload={"winner": winner, "reason": reason},
            callback=lambda ok, payload: self._finish_resolution(deal_id, ok, payload),
        )

    def _finish_resolution(self, deal_id: int, ok, payload):
        self._resolving_deals.discard(deal_id)
        if not ok or not isinstance(payload, dict):
            self._show_popup("Escrow not resolved", self._extract_detail(payload) or "The deal remains frozen. Refresh and try again.")
            return
        winner = str(payload.get("winner_name") or "the selected participant")
        amount = float(payload.get("amount") or 0)
        self._show_popup("Escrow resolved", f"GHS {amount:,.2f} was credited to {winner}.")
        self.load_disputes()


Builder.load_string(KV)
