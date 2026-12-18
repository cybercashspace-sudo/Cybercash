import asyncio
from unittest.mock import AsyncMock, patch

from backend.models import Account, BillOrderEmailOutbox, JournalEntry, Transaction, User, UserNotification, Wallet


def _bill_user(db_session, email="bill_user@test.com", balance=100.0):
    user = User(email=email, password_hash="hash", is_active=True, is_verified=True, full_name="Bill Customer")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    wallet = Wallet(user_id=user.id, balance=balance, currency="GHS")
    db_session.add(wallet)
    db_session.commit()
    from backend.core.security import create_access_token

    return user, wallet, {"Authorization": f"Bearer {create_access_token(data={'sub': str(user.id)})}"}


def _submit(client, headers, **overrides):
    payload = {
        "biller": "ECG",
        "account_number": "METER-12345",
        "amount": "25.50",
        "reference": "Monthly electricity",
    }
    payload.update(overrides)
    return client.post("/api/bills/orders", json=payload, headers=headers)


def test_bill_order_is_pending_reserves_funds_and_queues_email(client, db_session):
    user, wallet, headers = _bill_user(db_session)
    headers["Idempotency-Key"] = "bill-order-001"
    with patch("backend.services.bill_order_email_outbox.schedule_bill_order_email") as schedule:
        response = _submit(client, headers)

    assert response.status_code == 201
    data = response.json()
    assert data["type"] == "BILL_PAYMENT"
    assert data["status"] == "pending"
    assert data["amount"] == 25.5
    db_session.refresh(wallet)
    assert float(wallet.balance) == 74.5
    tx = db_session.query(Transaction).filter_by(user_id=user.id).one()
    assert tx.status == "pending"
    assert tx.entry_type == "debit"
    job = db_session.query(BillOrderEmailOutbox).filter_by(transaction_id=tx.id).one()
    assert job.status == "pending"
    schedule.assert_called_once_with(job.id)


def test_bill_order_retry_does_not_debit_or_email_twice(client, db_session):
    _user, wallet, headers = _bill_user(db_session, email="bill_retry@test.com")
    headers["Idempotency-Key"] = "bill-order-retry"
    with patch("backend.services.bill_order_email_outbox.schedule_bill_order_email") as schedule:
        first = _submit(client, headers)
        second = _submit(client, headers)

    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    db_session.refresh(wallet)
    assert float(wallet.balance) == 74.5
    assert db_session.query(Transaction).count() == 1
    assert db_session.query(BillOrderEmailOutbox).count() == 1
    schedule.assert_called_once()


def test_bill_email_contains_fulfillment_details_and_is_deduplicated(client, db_session, monkeypatch):
    import backend.core.config as config
    from backend.services.bill_order_email_outbox import process_bill_order_email_outbox

    monkeypatch.setattr(config.settings, "BILL_ORDER_EMAIL", "cybercashspace@gmail.com")
    _user, _wallet, headers = _bill_user(db_session, email="bill_ops@test.com")
    headers["Idempotency-Key"] = "bill-order-email"
    with patch("backend.services.bill_order_email_outbox.schedule_bill_order_email"):
        response = _submit(client, headers)
    job = db_session.query(BillOrderEmailOutbox).one()
    sender = AsyncMock(return_value={"status": "queued", "provider": "resend"})
    with patch("backend.services.bill_order_email_outbox.send_email", new=sender):
        assert asyncio.run(process_bill_order_email_outbox(outbox_ids=[job.id])) == 1

    sender.assert_awaited_once()
    subject, recipients, body = sender.await_args.args
    assert subject == f"Manual bill order BILL-{response.json()['id']}"
    assert recipients == ["cybercashspace@gmail.com"]
    assert "Bill Customer" in body
    assert "bill_ops@test.com" in body
    assert "ECG" in body
    assert "METER-12345" in body
    assert "GHS 25.50" in body
    assert "Monthly electricity" in body
    assert "Pending manual completion" in body
    assert "pin" not in body.lower()
    assert sender.await_args.kwargs["idempotency_key"] == job.idempotency_key
    db_session.refresh(job)
    assert job.status == "sent"


def test_bill_order_key_conflict_and_insufficient_balance(client, db_session):
    user, wallet, headers = _bill_user(db_session, email="bill_low@test.com", balance=10.0)
    headers["Idempotency-Key"] = "bill-order-conflict"
    with patch("backend.services.bill_order_email_outbox.schedule_bill_order_email"):
        ok = _submit(client, headers, amount="8.00")
        conflict = _submit(client, headers, amount="9.00")
    assert ok.status_code == 201
    assert conflict.status_code == 409
    db_session.refresh(wallet)
    assert float(wallet.balance) == 2.0

    low_user, low_wallet, low_headers = _bill_user(db_session, email="bill_insufficient@test.com", balance=2.0)
    low_headers["Idempotency-Key"] = "bill-order-too-large"
    rejected = _submit(client, low_headers)
    assert rejected.status_code == 400
    assert "Insufficient wallet balance" in rejected.json()["detail"]
    assert db_session.query(Transaction).filter_by(user_id=low_user.id).count() == 0
    assert db_session.query(BillOrderEmailOutbox).count() == 1


def test_bill_order_validates_required_fields(client, db_session):
    _user, _wallet, headers = _bill_user(db_session, email="bill_validation@test.com")
    response = client.post(
        "/api/bills/orders",
        json={"biller": "", "account_number": "", "amount": "0", "reference": ""},
        headers=headers,
    )
    assert response.status_code == 422



def _admin_headers(db_session):
    admin = User(
        email="manual_admin@test.com",
        password_hash="hash",
        is_active=True,
        is_verified=True,
        is_admin=True,
        role="admin",
        full_name="Manual Admin",
    )
    db_session.add(admin)
    db_session.commit()
    from backend.core.security import create_access_token

    return {"Authorization": f"Bearer {create_access_token(data={'sub': str(admin.id)})}"}


def test_admin_can_complete_manual_bill_once_and_settle_ledger(client, db_session):
    user, wallet, headers = _bill_user(db_session, email="bill_complete@test.com")
    headers["Idempotency-Key"] = "bill-complete"
    admin_headers = _admin_headers(db_session)
    with patch("backend.services.bill_order_email_outbox.schedule_bill_order_email"):
        created = _submit(client, headers)
    tx_id = created.json()["id"]

    queue = client.get("/admin/manual-orders", headers=admin_headers)
    assert queue.status_code == 200
    assert [row["id"] for row in queue.json()] == [tx_id]
    assert queue.json()[0]["account_number"] == "METER-12345"

    completed = client.post(
        f"/admin/manual-orders/{tx_id}/status",
        json={"status": "completed"},
        headers=admin_headers,
    )
    assert completed.status_code == 200
    assert completed.json()["status"] == "completed"
    repeated = client.post(
        f"/admin/manual-orders/{tx_id}/status",
        json={"status": "completed"},
        headers=admin_headers,
    )
    assert repeated.status_code == 200
    assert repeated.json()["duplicate"] is True

    db_session.refresh(wallet)
    tx = db_session.query(Transaction).filter_by(id=tx_id).one()
    assert float(wallet.balance) == 74.5
    assert tx.status == "completed"
    assert db_session.query(JournalEntry).filter_by(transaction_id=tx_id).count() == 2
    payable = db_session.query(Account).filter_by(name="Provider Orders Payable (Liability)").one()
    assert float(payable.balance) == 0.0
    assert db_session.query(UserNotification).filter_by(transaction_id=tx_id).count() == 1


def test_admin_failed_manual_bill_refunds_once_and_rejects_non_admin(client, db_session):
    _user, wallet, headers = _bill_user(db_session, email="bill_failed@test.com")
    headers["Idempotency-Key"] = "bill-failed"
    with patch("backend.services.bill_order_email_outbox.schedule_bill_order_email"):
        created = _submit(client, headers)
    tx_id = created.json()["id"]

    denied = client.get("/admin/manual-orders", headers=headers)
    assert denied.status_code == 403

    admin_headers = _admin_headers(db_session)
    failed = client.post(
        f"/admin/manual-orders/{tx_id}/status",
        json={"status": "failed"},
        headers=admin_headers,
    )
    assert failed.status_code == 200
    assert failed.json()["status"] == "failed"
    again = client.post(
        f"/admin/manual-orders/{tx_id}/status",
        json={"status": "failed"},
        headers=admin_headers,
    )
    assert again.status_code == 200
    assert again.json()["duplicate"] is True

    db_session.refresh(wallet)
    tx = db_session.query(Transaction).filter_by(id=tx_id).one()
    assert float(wallet.balance) == 100.0
    assert tx.status == "failed"
    assert db_session.query(JournalEntry).filter_by(transaction_id=tx_id).count() == 2
    payable = db_session.query(Account).filter_by(name="Provider Orders Payable (Liability)").one()
    assert float(payable.balance) == 0.0
    assert db_session.query(UserNotification).filter_by(transaction_id=tx_id).count() == 1
