from screens.dashboard import DashboardScreen


def test_user_dashboard_transaction_popup_matches_agent_receipt(monkeypatch):
    captured = {}

    def capture(_screen, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr("screens.dashboard.show_message_dialog", capture)

    class Harness:
        _parse_metadata = staticmethod(DashboardScreen._parse_metadata)
        _friendly_title = DashboardScreen._friendly_title

    transaction = {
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

    DashboardScreen._show_recent_transaction_details(Harness(), transaction)

    assert captured["title"] == "Transaction details"
    assert "Sender: Ama Sender (0241234567)" in captured["message"]
    assert "Receiver: Kojo Receiver (0207654321)" in captured["message"]
    assert "Amount: GHS 25.00" in captured["message"]
    assert "Fees: GHS 1.25" in captured["message"]
    assert "Reference: TRX-42" in captured["message"]
    assert "Status: Completed" in captured["message"]
