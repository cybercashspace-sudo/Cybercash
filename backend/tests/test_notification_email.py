import asyncio
from types import SimpleNamespace

import pytest

from backend.services import notification


@pytest.mark.asyncio
async def test_send_to_users_sends_once_per_unique_email(monkeypatch):
    sends = []

    async def fake_send_email(subject, recipients, body):
        sends.append((subject, recipients, body))
        return {"status": "queued", "provider": "email"}

    monkeypatch.setattr(notification, "send_email", fake_send_email)
    users = [
        SimpleNamespace(id=1, email="Person@example.com"),
        SimpleNamespace(id=2, email=" person@example.com "),
        SimpleNamespace(id=3, email="other@example.com"),
    ]

    result = await notification.NotificationService().send_to_users(users, "Notice")

    assert result == {
        "status": "queued",
        "provider": "email",
        "recipient_count": 2,
        "sent_count": 2,
        "failed_count": 0,
    }
    assert len(sends) == 2
    assert all(len(recipients) == 1 for _, recipients, _ in sends)
    assert {recipients[0] for _, recipients, _ in sends} == {
        "person@example.com",
        "other@example.com",
    }


@pytest.mark.asyncio
async def test_send_to_users_delivers_concurrently_with_a_bounded_limit(monkeypatch):
    active_sends = 0
    maximum_active_sends = 0

    async def fake_send_email(subject, recipients, body):
        nonlocal active_sends, maximum_active_sends
        active_sends += 1
        maximum_active_sends = max(maximum_active_sends, active_sends)
        await asyncio.sleep(0.01)
        active_sends -= 1
        return {"status": "queued", "provider": "email"}

    monkeypatch.setattr(notification, "send_email", fake_send_email)
    users = [
        SimpleNamespace(id=index, email=f"person{index}@example.com")
        for index in range(12)
    ]

    result = await notification.NotificationService().send_to_users(users, "Notice")

    assert result["status"] == "queued"
    assert result["sent_count"] == len(users)
    assert maximum_active_sends == notification._EMAIL_NOTIFICATION_CONCURRENCY


@pytest.mark.asyncio
async def test_send_to_user_does_not_fallback_to_sms_without_email(monkeypatch):
    async def fail_if_called(*args, **kwargs):
        raise AssertionError("Email must not be attempted without a valid address")

    monkeypatch.setattr(notification, "send_email", fail_if_called)
    user = SimpleNamespace(id=4, email=None)

    result = await notification.NotificationService().send_to_user(user, "Notice")

    assert result["status"] == "error"
    assert result["provider"] == "email"
    assert "valid account email" in result["detail"]


@pytest.mark.asyncio
async def test_send_transaction_notification_sends_for_completed_transaction(monkeypatch):
    sends = []

    async def fake_send_email(subject, recipients, body):
        sends.append((subject, recipients, body))
        return {"status": "queued", "provider": "email"}

    monkeypatch.setattr(notification, "send_email", fake_send_email)
    user = SimpleNamespace(id=7, email="customer@example.com")

    result = await notification.NotificationService().send_transaction_notification(
        user,
        "deposit",
        250.0,
        currency="GHS",
        subject="Transaction update",
    )

    assert result["status"] == "queued"
    assert len(sends) == 1
    assert sends[0][0] == "Cyber Cash | Transaction update"
    assert "deposit" in sends[0][2].lower()
    assert "250" in sends[0][2]
    assert "ghs" in sends[0][2].lower()


@pytest.mark.asyncio
async def test_transfer_email_includes_both_party_names_and_numbers_safely(monkeypatch):
    sends = []

    async def fake_send_email(subject, recipients, body, **kwargs):
        sends.append((subject, recipients, body, kwargs))
        return {"status": "queued", "provider": "email"}

    monkeypatch.setattr(notification, "send_email", fake_send_email)
    user = SimpleNamespace(id=8, email="sender@example.com")

    result = await notification.NotificationService().send_transaction_notification(
        user,
        "transfer",
        25,
        direction="send",
        sender_name="Ama Mensah",
        sender_number="0241234567",
        receiver_name="Kojo <Test>",
        receiver_number="0207654321",
        fee="1.25",
        reference="TRX-42",
        idempotency_key="transaction:8:user:8:success",
    )

    assert result["status"] == "queued"
    assert len(sends) == 1
    body = sends[0][2]
    assert "Sender: Ama Mensah (0241234567)" in body
    assert "Receiver: Kojo &lt;Test&gt; (0207654321)" in body
    assert "Fees: GHS 1.25" in body
    assert "Reference: TRX-42" in body
    assert sends[0][3]["idempotency_key"] == "transaction:8:user:8:success"


@pytest.mark.asyncio
async def test_transfer_received_email_has_registered_parties_amount_reference_and_unique_key(monkeypatch):
    sends = []

    async def fake_send_email(subject, recipients, body, **kwargs):
        sends.append((subject, recipients, body, kwargs))
        return {"status": "queued", "provider": "email"}

    monkeypatch.setattr(notification, "send_email", fake_send_email)
    user = SimpleNamespace(id=9, email="receiver@example.com")

    result = await notification.NotificationService().send_transaction_notification(
        user,
        "transfer",
        "75.50",
        direction="receive",
        subject="Transfer received",
        sender_name="Kwame Sender",
        sender_number="0241112233",
        receiver_name="Ama Receiver",
        receiver_number="0204445566",
        fee="0.38",
        reference="TRX-98765",
        idempotency_key="transaction:99:user:9:success",
    )

    assert result["status"] == "queued"
    assert len(sends) == 1
    subject, recipients, body, options = sends[0]
    assert subject == "Cyber Cash | Transfer received"
    assert recipients == ["receiver@example.com"]
    assert "received GHS 75.50" in body
    assert "Sender: Kwame Sender (0241112233)" in body
    assert "Receiver: Ama Receiver (0204445566)" in body
    assert "Fees: GHS 0.38" in body
    assert "Reference: TRX-98765" in body
    assert options["idempotency_key"] == "transaction:99:user:9:success"
    assert "Cyber Cash" in body
    assert 'assets/home/01_branding/cyber_cash_shield_logo.png' in body
    assert "<th" in body and "<td" in body



@pytest.mark.parametrize(
    ("transaction_type", "expected_label"),
    [
        ("AGENT_WITHDRAWAL", "withdrawal"),
        ("LOAN_DISBURSE", "loan disbursement"),
        ("LOAN_REPAY", "loan repayment"),
        ("INVESTMENT_CREATE", "investment"),
        ("INVESTMENT_PAYOUT", "investment payout"),
        ("ESCROW_CREATE", "escrow funding"),
        ("ESCROW_RELEASE", "escrow release"),
        ("CARD_LOAD", "card top-up"),
        ("CARD_SPEND", "card purchase"),
        ("DATA", "data bundle purchase"),
        ("AIRTIME", "airtime purchase"),
    ],
)
def test_transaction_types_have_user_friendly_notification_labels(transaction_type, expected_label):
    assert notification._humanize_transaction_type(transaction_type) == expected_label



@pytest.mark.asyncio
async def test_crypto_receipt_preserves_currency_precision_and_escapes_dynamic_values(monkeypatch):
    sends = []

    async def fake_send_email(subject, recipients, body, **kwargs):
        sends.append((subject, recipients, body, kwargs))
        return {"status": "queued", "provider": "email"}

    monkeypatch.setattr(notification, "send_email", fake_send_email)
    user = SimpleNamespace(id=10, email="crypto@example.com", full_name="<Ari>")
    result = await notification.NotificationService().send_transaction_notification(
        user,
        "btc deposit",
        "0.00001234",
        currency="BTC",
        fee="0.00000012",
        reference="BTC-REF-10",
    )

    assert result["status"] == "queued"
    subject, recipients, body, _ = sends[0]
    assert subject == "Cyber Cash | Transaction update"
    assert recipients == ["crypto@example.com"]
    assert "BTC 0.00001234" in body
    assert "BTC 0.00000012" in body
    assert "BTC-REF-10" in body
    assert "&lt;Ari&gt;" in body


@pytest.mark.asyncio
async def test_plain_account_notification_uses_app_brand_logo_and_escaped_text(monkeypatch):
    sends = []

    async def capture_email(subject, recipients, body, **kwargs):
        sends.append((subject, recipients, body, kwargs))
        return {"status": "queued", "provider": "email"}

    monkeypatch.setattr(notification, "send_email", capture_email)
    monkeypatch.setattr(
        notification.settings,
        "MAIL_LOGO_URL",
        "https://example.test/cyber-cash-logo.png",
    )
    user = SimpleNamespace(id=91, email="brand@example.com", full_name="Brand User")

    result = await notification.NotificationService().send_to_user(
        user,
        "Your <b>request</b> is ready.",
        subject="Request update",
        idempotency_key="notice:91:request",
    )

    assert result["status"] == "queued"
    subject, recipients, body, kwargs = sends[0]
    assert subject == "Cyber Cash | Request update"
    assert recipients == ["brand@example.com"]
    assert "Cyber Cash" in body
    assert "https://example.test/cyber-cash-logo.png" in body
    assert "Your &lt;b&gt;request&lt;/b&gt; is ready." in body
    assert kwargs["idempotency_key"] == "notice:91:request"


@pytest.mark.asyncio
async def test_transaction_receipt_includes_escaped_service_details(monkeypatch):
    sends = []

    async def capture_email(subject, recipients, body, **kwargs):
        sends.append((subject, body))
        return {"status": "queued", "provider": "email"}

    monkeypatch.setattr(notification, "send_email", capture_email)
    user = SimpleNamespace(id=92, email="receipt@example.com", full_name="Receipt User")

    result = await notification.NotificationService().send_transaction_notification(
        user,
        "airtime",
        "5",
        reference="AIR-92",
        details={"Network": "MTN", "Mobile number": "<script>0547000092</script>"},
        idempotency_key="transaction:92:email:user:92:success",
    )

    assert result["status"] == "queued"
    assert sends[0][0] == "Cyber Cash | Transaction update"
    assert "Network" in sends[0][1] and "MTN" in sends[0][1]
    assert "&lt;script&gt;0547000092&lt;/script&gt;" in sends[0][1]
    assert "<script>" not in sends[0][1]
