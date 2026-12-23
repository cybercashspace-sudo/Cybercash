from pathlib import Path
from types import SimpleNamespace

from kivymd.app import MDApp

from core.bottom_nav import BottomNavBar
from features.bitcoin import bitcoin_screen as bitcoin_module
from kivy_app import SCREEN_SPECS


def test_send_screen_uses_short_copy_and_single_shared_bottom_navigation():
    from screens.p2p_transfer import KV as send_kv

    assert SCREEN_SPECS["p2p_transfer"] == ("screens.p2p_transfer", "P2PTransferScreen")
    assert 'text: "Send Money"' in send_kv
    assert 'text: "GHS 100 daily free; 0.5% fee above the limit."' in send_kv
    assert 'root.feedback_hint' not in send_kv
    assert send_kv.count("BottomNavBar:") == 1
    assert 'nav_variant: "send"' in send_kv
    assert 'active_target: "p2p_transfer"' in send_kv
    assert 'on_release: root.go_back()' in send_kv


def test_send_preview_is_concise_and_preserves_fee_total():
    from screens.p2p_transfer import P2PTransferScreen

    class _Harness:
        _p2p_free_remaining = 100.0
        transfer_preview = ""
        _parse_amount = staticmethod(P2PTransferScreen._parse_amount)
        update_transfer_preview = P2PTransferScreen.update_transfer_preview

    screen = _Harness()
    screen.update_transfer_preview("150")
    assert screen.transfer_preview == "Recipient gets GHS 150.00 | fee GHS 0.25 | total GHS 150.25"


def test_review_and_send_popup_shows_verified_receiver_name(monkeypatch):
    from screens import p2p_transfer
    from screens.p2p_transfer import P2PTransferScreen

    shown = []
    monkeypatch.setattr(
        p2p_transfer,
        "show_confirm_dialog",
        lambda owner, **kwargs: shown.append(kwargs),
    )

    class _Harness:
        _transfer_generation = 4
        transfer_button_text = ""
        _is_screen_active = lambda self: True
        _set_feedback = lambda self, *_args: None
        _release_transfer = lambda self, *_args: None

        def _show_transfer_confirmation(self, *args, **kwargs):
            return P2PTransferScreen._show_transfer_confirmation(self, *args, **kwargs)

    screen = _Harness()
    P2PTransferScreen._apply_recipient_preview(
        screen,
        True,
        {
            "recipient_name": " Ama   Mensah ",
            "recipient_number": "0241234567",
            "recipient_registered": True,
        },
        "0241234567",
        25.0,
        100.0,
        4,
    )

    assert len(shown) == 1
    assert shown[0]["title"] == "Review and send"
    assert "Receiver: Ama Mensah" in shown[0]["message"]
    assert "MoMo number: 0241234567" in shown[0]["message"]
    assert "Amount: GHS 25.00" in shown[0]["message"]


def test_send_wallet_load_is_dispatched_off_the_ui_thread(monkeypatch):
    from screens import p2p_transfer

    started = []

    class _Thread:
        def __init__(self, *, target, args, daemon):
            started.append((target, args, daemon))

        def start(self):
            started[-1] = (*started[-1], "started")

    class _Harness:
        _wallet_loading = False
        _load_wallet_worker = p2p_transfer.P2PTransferScreen._load_wallet_worker

    monkeypatch.setattr(p2p_transfer.threading, "Thread", _Thread)
    p2p_transfer.P2PTransferScreen.load_wallet(_Harness())

    assert started and started[0][0].__name__ == "_load_wallet_worker"
    assert started[0][-1] == "started"


def test_btc_screen_has_back_and_airtime_bottom_navigation():
    kv = Path(bitcoin_module.__file__).with_name("bitcoin_screen.kv").read_text(encoding="utf-8")

    assert kv.count("BottomNavBar:") == 1
    assert 'nav_variant: "default"' in kv
    assert 'text: "Back"' in kv
    assert 'on_release: root.go_back()' in kv
    assert 'from core.screen_actions import ActionScreen' in Path(bitcoin_module.__file__).read_text(encoding="utf-8")


def test_cards_bottom_nav_item_routes_to_registered_card_screen(monkeypatch):
    cards_item = next(item for item in BottomNavBar._variants["default"] if item["label"] == "Cards")
    assert cards_item["target"] == "virtual_card"
    assert SCREEN_SPECS[cards_item["target"]] == ("screens.cards", "VirtualCardScreen")
    escrow_item = next(item for item in BottomNavBar._variants["default"] if item["label"] == "Escrow")
    assert escrow_item["target"] == "escrow"
    assert SCREEN_SPECS[escrow_item["target"]] == ("screens.escrow", "EscrowScreen")

    calls = []
    app = SimpleNamespace(
        root=SimpleNamespace(current="btc"),
        go_to_screen=lambda target, **kwargs: calls.append((target, kwargs)) or True,
    )

    class _NavHarness:
        _navigate = BottomNavBar._navigate

        @staticmethod
        def _sync_selection_to_current_screen():
            pass

    monkeypatch.setattr(MDApp, "get_running_app", staticmethod(lambda: app))
    monkeypatch.setattr("core.bottom_nav.tap_feedback", lambda: None)
    _NavHarness()._navigate(cards_item["target"])

    assert calls and calls[0][0] == "virtual_card"


def test_cards_and_escrow_bottom_nav_recover_if_app_router_declines(monkeypatch):
    from core import bottom_nav

    calls = []

    class _Manager:
        current = "home"
        screens = set()

        def has_screen(self, target):
            return target in self.screens

    manager = _Manager()
    app = SimpleNamespace(
        root=manager,
        go_to_screen=lambda *_args, **_kwargs: False,
        ensure_screen=lambda target: manager.screens.add(target) or True,
    )

    class _NavHarness:
        _navigate = BottomNavBar._navigate

        @staticmethod
        def _sync_selection_to_current_screen():
            pass

    monkeypatch.setattr(MDApp, "get_running_app", staticmethod(lambda: app))
    monkeypatch.setattr(bottom_nav, "tap_feedback", lambda: None)
    monkeypatch.setattr(
        bottom_nav,
        "navigate",
        lambda _manager, target, **_kwargs: calls.append(target) or True,
    )

    nav = _NavHarness()
    nav._navigate("virtual_card")
    nav._navigate("escrow")

    assert calls == ["virtual_card", "escrow"]



def test_cards_bottom_nav_opens_registered_screen_without_router(monkeypatch):
    from core import bottom_nav

    calls = []

    class _Manager:
        current = "home"
        screens = set()

        def has_screen(self, target):
            return target in self.screens

    manager = _Manager()
    app = SimpleNamespace(
        root=manager,
        go_to_screen=lambda *_args, **_kwargs: calls.append("router") or False,
        ensure_screen=lambda target: manager.screens.add(target) or True,
    )

    class _NavHarness:
        _navigate = BottomNavBar._navigate

        @staticmethod
        def _sync_selection_to_current_screen():
            pass

    monkeypatch.setattr(MDApp, "get_running_app", staticmethod(lambda: app))
    monkeypatch.setattr(bottom_nav, "tap_feedback", lambda: None)
    monkeypatch.setattr(
        bottom_nav,
        "navigate",
        lambda _manager, target, **_kwargs: calls.append(target) or True,
    )

    _NavHarness()._navigate("virtual_card")

    assert "virtual_card" in manager.screens
    assert calls == ["virtual_card"]

def test_cards_bottom_nav_hit_target_includes_icon_and_label():
    from kivy.uix.behaviors import ButtonBehavior
    from core.bottom_nav import _BottomNavItem, _BottomNavIconCard
    from components.notification_badge import NotificationBadge
    from kivymd.uix.card import MDCard
    from kivymd.uix.label import MDIcon

    assert ButtonBehavior in _BottomNavItem.__mro__
    # The background card owns the icon tap; its visual MDIcon is passive, so
    # it cannot swallow touches before the card's on_release handler.
    assert ButtonBehavior in MDCard.__mro__
    assert ButtonBehavior not in MDIcon.__mro__
    # The icon tile is visual only, so its ButtonBehavior cannot intercept the
    # parent nav item's click before the shared Cards callback receives it.
    assert _BottomNavIconCard.on_touch_down(None, None) is False
    assert _BottomNavIconCard.on_touch_move(None, None) is False
    assert _BottomNavIconCard.on_touch_up(None, None) is False
    assert NotificationBadge.on_touch_down(None, None) is False
    assert NotificationBadge.on_touch_move(None, None) is False
    assert NotificationBadge.on_touch_up(None, None) is False


def test_every_bottom_navigation_variant_uses_four_apk_buttons():
    assert BottomNavBar._variants
    assert all(len(items) == 4 for items in BottomNavBar._variants.values())


def test_agent_dashboard_uses_registered_four_button_navigation():
    assert SCREEN_SPECS["agent_dashboard"] == ("features.agent.agent_dashboard", "AgentDashboard")
    from features.agent import agent_dashboard

    kv = Path(agent_dashboard.__file__).with_name("agent_dashboard.kv").read_text(encoding="utf-8")
    assert kv.count("BottomNavBar:") == 1
    assert 'nav_variant: "agent_dashboard"' in kv
    assert 'active_target: "agent_dashboard"' in kv
    assert "Loading agent dashboard..." in kv


def test_bottom_nav_glyph_is_centered_in_icon_card():
    import inspect
    from core.bottom_nav import BottomNavBar

    source = inspect.getsource(BottomNavBar._rebuild)
    assert 'pos_hint={"center_x": 0.5, "center_y": 0.5}' in source
    assert 'halign="center"' in source
    assert 'valign="middle"' in source
    assert "AnchorLayout(" in source
    assert 'anchor_x="center"' in source
    assert 'anchor_y="center"' in source
    assert "icon_size = dp(32 * layout_scale)" in source
    assert "text_size=(icon_size, icon_size)" in source



def test_dashboard_deposit_and_withdraw_icons_are_centered_in_icon_cards():
    from screens.dashboard import KV

    actions = (
        ('on_release: root.go_to_deposit()', 'icon: "plus"'),
        ('on_release: root.go_to_withdraw()', 'icon: "cash-minus"'),
    )
    for route_marker, icon_marker in actions:
        start = KV.index(route_marker)
        block = KV[start:start + 1400]
        assert icon_marker in block
        assert "AnchorLayout:" in block
        assert 'anchor_x: "center"' in block
        assert 'anchor_y: "center"' in block
        assert "pos: self.parent.center_x" not in block

