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
    assert sends[0][0] == "Deposit completed"
    assert "deposit" in sends[0][2].lower()
    assert "250" in sends[0][2]
    assert "ghs" in sends[0][2].lower()
    assert "Transaction details" in sends[0][2]
    assert "Status" in sends[0][2]


@pytest.mark.asyncio
async def test_transaction_email_uses_event_subject_and_escapes_detail_rows(monkeypatch):
    sends = []

    async def fake_send_email(subject, recipients, body, **kwargs):
        sends.append((subject, recipients, body, kwargs))
        return {"status": "queued", "provider": "email"}

    monkeypatch.setattr(notification, "send_email", fake_send_email)
    user = SimpleNamespace(id=10, email="customer@example.com", full_name="Ama Customer")

    await notification.NotificationService().send_transaction_notification(
        user,
        "withdrawal",
        14,
        fee="1.40",
        reference="WD-100",
    )

    subject, recipients, body, _ = sends[0]
    assert subject == "Withdrawal completed"
    assert recipients == ["customer@example.com"]
    assert "Hello Ama Customer" in body
    assert "Withdrawal" in body
    assert "GHS 14.00" in body
    assert "GHS 1.40" in body
    assert "WD-100" in body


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
    assert "Ama Mensah (0241234567)" in body
    assert "Kojo &lt;Test&gt; (0207654321)" in body
    assert "Fee" in body and "GHS 1.25" in body
    assert "Reference" in body and "TRX-42" in body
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
    assert subject == "Transfer received"
    assert recipients == ["receiver@example.com"]
    assert "received GHS 75.50" in body
    assert "Kwame Sender (0241112233)" in body
    assert "Ama Receiver (0204445566)" in body
    assert "Fee" in body and "GHS 0.38" in body
    assert "Reference" in body and "TRX-98765" in body
    assert options["idempotency_key"] == "transaction:99:user:9:success"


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
async def test_user_email_rejects_corrupted_message_and_backend_subject(monkeypatch):
    sends = []

    async def fake_send_email(subject, recipients, body):
        sends.append((subject, recipients, body))
        return {"status": "queued", "provider": "email"}

    monkeypatch.setattr(notification, "send_email", fake_send_email)
    user = SimpleNamespace(id=11, email="customer@example.com")

    result = await notification.NotificationService().send_to_user(
        user,
        "no('';lko{]a11" + chr(224) + "`$)",
        subject="OperationalError: postgresql://private:secret@db.example/app",
    )

    assert result["status"] == "queued"
    assert len(sends) == 1
    subject, recipients, body = sends[0]
    assert subject == "Something went wrong on the server. Please try again."
    assert recipients == ["customer@example.com"]
    assert "A CYBER CASH account update is available." in body
    assert "private:secret" not in subject + body
    assert "postgresql://" not in subject + body

