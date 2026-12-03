from backend.core.security import create_access_token
from backend.models import Account, Agent, AuditLog, JournalEntry, LedgerEntry, Transaction, TransferEmailOutbox, User, Wallet
from backend.services.reconciliation_service import _wallet_available_delta


def _auth_headers(user_id: int) -> dict:
    token = create_access_token(data={"sub": str(user_id)})
    return {"Authorization": f"Bearer {token}"}


def _create_user_with_wallet(
    db_session,
    *,
    email: str,
    phone_number: str,
    balance: float,
) -> User:
    user = User(
        email=email,
        phone_number=phone_number,
        password_hash="hash",
        is_active=True,
        is_verified=True,
        role="user",
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    wallet = Wallet(user_id=user.id, currency="GHS", balance=balance)
    db_session.add(wallet)
    db_session.commit()
    return user


def _set_active_agent(db_session, user: User, *, float_balance: float = 0.0) -> Agent:
    agent = Agent(
        user_id=user.id,
        status="active",
        commission_rate=0.02,
        float_balance=float_balance,
    )
    db_session.add(agent)
    db_session.commit()
    db_session.refresh(agent)
    return agent


def test_withdraw_to_agent_rejects_amount_below_one_ghs(client, db_session):
    sender = _create_user_with_wallet(
        db_session,
        email="withdraw_sender_min@test.com",
        phone_number="0241000001",
        balance=20.0,
    )
    recipient = _create_user_with_wallet(
        db_session,
        email="withdraw_agent_min@test.com",
        phone_number="0241000002",
        balance=0.0,
    )
    _set_active_agent(db_session, recipient)

    response = client.post(
        "/wallet/transfer",
        json={
            "recipient_wallet_id": "0241000002",
            "amount": 0.99,
            "currency": "GHS",
            "source_balance": "balance",
            "recipient_must_be_agent": True,
        },
        headers=_auth_headers(sender.id),
    )

    assert response.status_code == 400
    assert "minimum withdrawal amount is ghs 1.00" in response.json()["detail"].lower()


def test_withdraw_to_agent_rejects_non_agent_number(client, db_session):
    sender = _create_user_with_wallet(
        db_session,
        email="withdraw_sender_non_agent@test.com",
        phone_number="0241000011",
        balance=20.0,
    )
    _create_user_with_wallet(
        db_session,
        email="withdraw_non_agent_recipient@test.com",
        phone_number="0241000012",
        balance=0.0,
    )

    response = client.post(
        "/wallet/transfer",
        json={
            "recipient_wallet_id": "0241000012",
            "amount": 5.0,
            "currency": "GHS",
            "source_balance": "balance",
            "recipient_must_be_agent": True,
        },
        headers=_auth_headers(sender.id),
    )

    assert response.status_code == 400
    assert "not an active registered agent" in response.json()["detail"].lower()


def test_withdraw_to_agent_rejects_deactivated_user_account(client, db_session):
    sender = _create_user_with_wallet(
        db_session,
        email="withdraw_sender_inactive@test.com",
        phone_number="0241000013",
        balance=20.0,
    )
    recipient = _create_user_with_wallet(
        db_session,
        email="withdraw_inactive_agent@test.com",
        phone_number="0241000014",
        balance=0.0,
    )
    _set_active_agent(db_session, recipient)
    recipient.is_active = False
    db_session.commit()

    response = client.post(
        "/wallet/transfer",
        json={
            "recipient_wallet_id": "0241000014",
            "amount": 5.0,
            "currency": "GHS",
            "source_balance": "balance",
            "recipient_must_be_agent": True,
        },
        headers=_auth_headers(sender.id),
    )

    assert response.status_code == 400
    assert "not an active registered agent" in response.json()["detail"].lower()


def test_withdraw_to_agent_rejects_suspended_agent_user(client, db_session):
    sender = _create_user_with_wallet(
        db_session,
        email="withdraw_sender_suspended@test.com",
        phone_number="0241000015",
        balance=20.0,
    )
    recipient = _create_user_with_wallet(
        db_session,
        email="withdraw_suspended_agent@test.com",
        phone_number="0241000016",
        balance=0.0,
    )
    _set_active_agent(db_session, recipient)
    recipient.status = "suspended"
    db_session.commit()

    response = client.post(
        "/wallet/transfer",
        json={
            "recipient_wallet_id": "0241000016",
            "amount": 5.0,
            "currency": "GHS",
            "source_balance": "balance",
            "recipient_must_be_agent": True,
        },
        headers=_auth_headers(sender.id),
    )

    assert response.status_code == 400
    assert "not an active registered agent" in response.json()["detail"].lower()


def test_withdraw_to_agent_accepts_valid_agent_number_from_one_ghs(client, db_session):
    sender = _create_user_with_wallet(
        db_session,
        email="withdraw_sender_success@test.com",
        phone_number="0241000021",
        balance=20.0,
    )
    recipient = _create_user_with_wallet(
        db_session,
        email="withdraw_agent_success@test.com",
        phone_number="0241000022",
        balance=0.0,
    )
    agent = _set_active_agent(db_session, recipient, float_balance=7.50)

    response = client.post(
        "/wallet/transfer",
        json={
            "recipient_wallet_id": "0241000022",
            "amount": 1.0,
            "currency": "GHS",
            "source_balance": "balance",
            "recipient_must_be_agent": True,
        },
        headers={**_auth_headers(sender.id), "Idempotency-Key": "withdraw-agent-success-001"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["recipient_is_agent"] is True
    assert payload["recipient_wallet_id"] == "0241000022"
    assert float(payload["transfer_fee"]) == 0.01
    assert float(payload["transfer_fee_rate"]) == 0.01
    assert float(payload["total_debited"]) == 1.01

    sender_wallet = db_session.query(Wallet).filter(Wallet.user_id == sender.id).first()
    recipient_wallet = db_session.query(Wallet).filter(Wallet.user_id == recipient.id).first()
    db_session.refresh(agent)
    assert sender_wallet is not None
    assert recipient_wallet is not None
    assert float(sender_wallet.balance) == 18.99
    assert float(recipient_wallet.balance) == 0.0
    assert float(agent.float_balance) == 8.50

    agent_receipt = (
        db_session.query(Transaction)
        .filter(Transaction.agent_id == agent.id, Transaction.user_id == recipient.id)
        .one()
    )
    receipt_metadata = __import__("json").loads(agent_receipt.metadata_json or "{}")
    assert receipt_metadata["destination_account"] == "agent_float"
    assert _wallet_available_delta(agent_receipt) == 0
    float_audit = db_session.query(AuditLog).filter_by(action="AGENT_FLOAT_CREDITED").one()
    assert float_audit.resource_type == "agent_float"
    assert float_audit.resource_id == agent.id

    sender_transaction = (
        db_session.query(Transaction)
        .filter(
            Transaction.user_id == sender.id,
            Transaction.idempotency_key == "withdraw-agent-success-001",
        )
        .one()
    )
    journal = db_session.query(JournalEntry).filter_by(transaction_id=sender_transaction.id).one()
    ledger = (
        db_session.query(LedgerEntry, Account.name)
        .join(Account, LedgerEntry.account_id == Account.id)
        .filter(LedgerEntry.journal_entry_id == journal.id)
        .all()
    )
    account_amounts = {name: (float(entry.debit), float(entry.credit)) for entry, name in ledger}
    assert account_amounts["Customer Wallets (Liability)"] == (1.01, 0.0)
    assert account_amounts["Agent Float (Liability)"] == (0.0, 1.0)
    assert account_amounts["Revenue - Transaction Fees"] == (0.0, 0.01)
    assert db_session.query(TransferEmailOutbox).count() == 2

    retry = client.post(
        "/wallet/transfer",
        json={
            "recipient_wallet_id": "0241000022",
            "amount": 1.0,
            "currency": "GHS",
            "source_balance": "balance",
            "recipient_must_be_agent": True,
        },
        headers={**_auth_headers(sender.id), "Idempotency-Key": "withdraw-agent-success-001"},
    )
    assert retry.status_code == 200
    db_session.refresh(agent)
    assert float(agent.float_balance) == 8.50
    assert db_session.query(TransferEmailOutbox).count() == 2
