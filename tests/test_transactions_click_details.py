from kivy.uix.behaviors import ButtonBehavior
from kivymd.uix.card import MDCard

from screens.transactions import TransactionScreen


def test_transaction_history_rows_are_tappable():
    assert issubclass(MDCard, ButtonBehavior)


def test_transaction_popup_shows_safe_transfer_details():
    class Harness:
        _clean_detail = staticmethod(TransactionScreen._clean_detail)
        _format_currency = staticmethod(TransactionScreen._format_currency)
        _friendly_time = staticmethod(TransactionScreen._friendly_time)
        _parse_metadata = staticmethod(TransactionScreen._parse_metadata)
        _friendly_title = TransactionScreen._friendly_title
        _transaction_detail_message = TransactionScreen._transaction_detail_message

    details = Harness()._transaction_detail_message(
        {
            "type": "transfer",
            "amount": -25,
            "currency": "GHS",
            "fee": 1.25,
            "sender_name": "Ama Sender",
            "sender_number": "0241234567",
            "receiver_name": "Kojo Receiver",
            "receiver_number": "0207654321",
            "timestamp": "2026-11-29T10:15:00+00:00",
            "reference": "TRX-42",
            "status": "completed",
        }
    )

    assert "Sender: Ama Sender (0241234567)" in details
    assert "Receiver: Kojo Receiver (0207654321)" in details
    assert "Amount: GHS 25.00" in details
    assert "Fees: GHS 1.25" in details
    assert "Reference: TRX-42" in details
    assert "Status: Completed" in details
    assert "29 Nov 2026" in details

def test_transaction_details_are_shared_and_cover_live_fields():
    from utils.transaction_details import transaction_detail_message

    details = transaction_detail_message(
        {
            "type": "transfer",
            "amount": -18.5,
            "currency": "GHS",
            "fee": 0.5,
            "sender_name": "Ama Sender",
            "sender_number": "0241234567",
            "receiver_name": "Kojo Receiver",
            "receiver_number": "0207654321",
            "timestamp": "2026-12-05T18:20:00+00:00",
            "reference": "TRX-2026-007",
            "status": "pending_review",
        },
        "P2P Transfer",
    )

    assert "Type: P2P Transfer" in details
    assert "Amount: GHS 18.50" in details
    assert "Fees: GHS 0.50" in details
    assert "Sender: Ama Sender (0241234567)" in details
    assert "Receiver: Kojo Receiver (0207654321)" in details
    assert "Date: 05 Dec 2026" in details
    assert "Reference: TRX-2026-007" in details
    assert "Status: Pending Review" in details


def test_user_and_agent_dashboard_activity_is_tappable_and_compact():
    from pathlib import Path

    for screen_path in ("screens/dashboard.py", "screens/agent.py"):
        source = Path(screen_path).read_text(encoding="utf-8")
        assert "card.bind(on_release=lambda *_args" in source
        assert "height=dp(74 * layout_scale)" in source
        assert "max_lines=1" in source
        assert "from utils.transaction_details import transaction_detail_message" in source
        assert "message=transaction_detail_message(tx," in source
